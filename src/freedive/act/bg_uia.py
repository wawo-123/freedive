"""CUA-grade background UIA pattern actuator & UIPI elevation pre-check (inspired by Skydive-CUA)."""
from __future__ import annotations

import ctypes
import sys


def _is_process_elevated(pid: int) -> bool | None:
    """Return True if process `pid` runs elevated (Admin/High IL), False if not, None if unknown."""
    if sys.platform != "win32" or pid <= 0:
        return None
    try:
        k32 = ctypes.windll.kernel32
        adv = ctypes.windll.advapi32
        hproc = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not hproc:
            return True  # Access denied commonly signals a higher integrity level.
        try:
            token = ctypes.c_void_p()
            if not adv.OpenProcessToken(hproc, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
                return None
            try:
                elev = ctypes.c_ulong(0)
                ret_len = ctypes.c_ulong(0)
                # TokenElevation = 20
                if adv.GetTokenInformation(token, 20, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)):
                    return bool(elev.value)
                return None
            finally:
                k32.CloseHandle(token)
        finally:
            k32.CloseHandle(hproc)
    except Exception:
        return None


def is_foreground_elevated_mismatch() -> bool:
    """True when the foreground window is elevated (Admin) while Freedive itself is not."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        self_elev = bool(ctypes.windll.shell32.IsUserAnAdmin())
        if self_elev:
            return False
        target_elev = _is_process_elevated(int(pid.value))
        return target_elev is True
    except Exception:
        return False


def try_background_invoke(control) -> bool:
    """Invoke a UIA control without moving the physical cursor."""
    if control is None:
        return False
    try:
        pat = control.GetInvokePattern()
        if pat is not None:
            pat.Invoke()
            return True
    except Exception:
        pass
    try:
        pat = control.GetSelectionItemPattern()
        if pat is not None:
            pat.Select()
            return True
    except Exception:
        pass
    return False


def try_background_set_value(control, text: str) -> bool:
    """Set a UIA input control's value without stealing focus or sending global keystrokes."""
    if control is None or not isinstance(text, str):
        return False
    try:
        pat = control.GetValuePattern()
        if pat is not None:
            pat.SetValue(text)
            return True
    except Exception:
        pass
    return False

"""Display enumeration and cursor position via Win32 (ctypes).

Coordinates are physical virtual-screen pixels with the origin at the primary
display's top-left, Y growing down. Secondary monitors to the left or above can
therefore have negative origins, matching Mapping's assumptions and mss's
capture rectangles.
"""
from __future__ import annotations

import ctypes
import re
from ctypes import wintypes

from .._win32 import ensure_dpi_aware
from ..types import DisplayGeometry

MONITORINFOF_PRIMARY = 1
MDT_EFFECTIVE_DPI = 0

_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_user32 = None


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MONITORENUMPROC = _FUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(wintypes.RECT),
    wintypes.LPARAM,
)


def _get_user32():
    global _user32
    if _user32 is None:
        dll = ctypes.WinDLL("user32", use_last_error=True)
        dll.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFOEXW)]
        dll.GetMonitorInfoW.restype = wintypes.BOOL
        dll.EnumDisplayMonitors.argtypes = [
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            _MONITORENUMPROC,
            wintypes.LPARAM,
        ]
        dll.EnumDisplayMonitors.restype = wintypes.BOOL
        dll.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        dll.GetCursorPos.restype = wintypes.BOOL
        _user32 = dll
    return _user32


def query_monitor_dpi_scale(hmonitor, shcore=None) -> float:
    """Return the monitor's Windows UI DPI scale factor (e.g. 1.0, 1.25, 1.5, 2.0).

    Used for diagnostics; DisplayGeometry coordinates themselves are already
    physical virtual-screen pixels under PerMonitorV2 DPI awareness (scale 1.0).
    """
    try:
        dll = shcore if shcore is not None else ctypes.WinDLL("shcore", use_last_error=True)
        get_dpi = getattr(dll, "GetDpiForMonitor", None)
        if get_dpi is None:
            return 1.0
        if hasattr(get_dpi, "argtypes"):
            get_dpi.argtypes = [
                wintypes.HMONITOR,
                ctypes.c_int,
                ctypes.POINTER(wintypes.UINT),
                ctypes.POINTER(wintypes.UINT),
            ]
            get_dpi.restype = ctypes.c_long
        dpi_x = wintypes.UINT()
        dpi_y = wintypes.UINT()
        if get_dpi(hmonitor, MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0 and dpi_x.value > 0:
            return round(dpi_x.value / 96.0, 4)
    except Exception:
        pass
    return 1.0


def _display_number(device: str, fallback: int) -> int:
    """'\\\\.\\DISPLAY2' -> 2 (stable per monitor), else the enumeration index."""
    match = re.search(r"(\d+)$", device or "")
    return int(match.group(1)) if match else fallback


def list_displays(*, user32=None) -> list[DisplayGeometry]:
    ensure_dpi_aware()
    api = user32 if user32 is not None else _get_user32()
    found: list[DisplayGeometry] = []

    def collect(hmonitor, _hdc, _rect, _lparam):
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not api.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return True
        rect = info.rcMonitor
        dpi_scale = query_monitor_dpi_scale(hmonitor) if user32 is None else 1.0
        found.append(
            DisplayGeometry(
                display_id=_display_number(info.szDevice, len(found) + 1),
                x=float(rect.left),
                y=float(rect.top),
                width_pt=float(rect.right - rect.left),
                height_pt=float(rect.bottom - rect.top),
                scale=1.0,
                is_main=bool(info.dwFlags & MONITORINFOF_PRIMARY),
                dpi_scale=float(dpi_scale),
                device=str(info.szDevice or ""),
            )
        )
        return True

    # Keep a reference to the callback for the duration of the call.
    callback = collect if user32 is not None else _MONITORENUMPROC(collect)
    if not api.EnumDisplayMonitors(None, None, callback, 0):
        err = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
        raise OSError(err, "EnumDisplayMonitors failed")
    found.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return found


def cursor_position(*, user32=None) -> tuple[float, float]:
    ensure_dpi_aware()
    api = user32 if user32 is not None else _get_user32()
    point = wintypes.POINT()
    if not api.GetCursorPos(ctypes.byref(point)):
        err = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
        raise OSError(err, "GetCursorPos failed")
    return float(point.x), float(point.y)

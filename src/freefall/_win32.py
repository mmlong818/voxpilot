"""Small Win32 helpers shared by the Windows-only backends.

ctypes only: no new dependency, and nothing here is imported on other platforms
except for the shared tag constant (which is plain data).
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

# Marks our own injected events in dwExtraInfo so the input hook can tell
# agent input from real user input, like Quartz's kCGEventSourceUserData tag.
OUR_TAG = 0x05C7D1FE

# Windows 10 1703+ Per-Monitor DPI Awareness V2 pseudo-handle (-4).
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
PROCESS_PER_MONITOR_DPI_AWARE = 2

_DPI_AWARE = False


def enable_dpi_awareness(*, user32=None, shcore=None) -> str:
    """Put the process in Per-Monitor DPI-aware mode.

    Returns the mode that succeeded: ``"per_monitor_v2"``, ``"per_monitor_v1"``,
    or ``"already_per_monitor"``. Raises RuntimeError if Per-Monitor DPI
    awareness cannot be established.
    """
    if user32 is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)

    # Windows 10 1703+ supports per-monitor awareness v2.
    set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if set_context is not None:
        if hasattr(set_context, "argtypes"):
            set_context.argtypes = [ctypes.c_void_p]
            set_context.restype = wintypes.BOOL
        if set_context(ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
            return "per_monitor_v2"

    # Earlier builds support v1. If the host already set a DPI mode, Windows
    # rejects changes (E_ACCESSDENIED). Verify the current mode still gives
    # physical pixels.
    if shcore is None:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
    set_awareness = getattr(shcore, "SetProcessDpiAwareness", None)
    if set_awareness is not None and hasattr(set_awareness, "argtypes"):
        set_awareness.argtypes = [ctypes.c_int]
        set_awareness.restype = ctypes.c_long
    if set_awareness is not None and set_awareness(PROCESS_PER_MONITOR_DPI_AWARE) == 0:
        return "per_monitor_v1"

    get_awareness = getattr(shcore, "GetProcessDpiAwareness", None)
    if get_awareness is not None:
        if hasattr(get_awareness, "argtypes"):
            get_awareness.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_int)]
            get_awareness.restype = ctypes.c_long
        current = ctypes.c_int()
        if get_awareness(None, ctypes.byref(current)) == 0 and current.value == PROCESS_PER_MONITOR_DPI_AWARE:
            return "already_per_monitor"

    raise RuntimeError("Per-monitor DPI awareness unavailable. Run Freefall in a fresh Python process.")


def ensure_dpi_aware() -> None:
    """Put the process in per-monitor DPI-aware mode (once).

    Display rects, cursor positions and mouse injection then all share the
    same physical virtual-screen pixel space instead of being virtualized by
    Windows at non-100% scaling.
    """
    global _DPI_AWARE
    if _DPI_AWARE or sys.platform != "win32":
        return
    enable_dpi_awareness()
    _DPI_AWARE = True


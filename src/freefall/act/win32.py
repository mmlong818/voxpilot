"""Live input injection on Windows via SendInput (ctypes, no extra dependencies).

Every injected mouse and keyboard event carries OUR_TAG in dwExtraInfo so the
low-level WH_KEYBOARD_LL / WH_MOUSE_LL hooks in `interrupt.py` / `interrupt_win.py`
can distinguish agent input from real user input (mirroring Quartz's
kCGEventSourceUserData tag on macOS).
"""
from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes

from .._win32 import OUR_TAG, ensure_dpi_aware
from .events import OSEvent
from .keys import WIN_EXTENDED_VKS, WIN_VK_CODES

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120
# On Windows, 1 physical mouse wheel notch (WHEEL_DELTA = 120) already scrolls 3 system lines (~120 px).
# `events.py` passes `e.dy` in line units (SCROLL_PX_PER_LINE = 40, so 1 notch = 3 lines).
# Multiply lines by 40 (WHEEL_DELTA // 3) so 3 lines == 120 == 1 real mouse wheel notch,
# eliminating the 3x overshoot that previously jumped an entire PDF page on a single scroll!
WIN_WHEEL_DELTA_PER_LINE = WHEEL_DELTA // 3  # 40
MAX_WHEEL_DATA = 32767
MIN_WHEEL_DATA = -32768

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ULONG_PTR = ctypes.c_size_t


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
    return inp


def _key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
    return inp


def _clamp_wheel(delta_lines: int) -> int:
    raw = int(delta_lines) * WIN_WHEEL_DELTA_PER_LINE
    return max(MIN_WHEEL_DATA, min(MAX_WHEEL_DATA, raw))


def normalize_absolute(x: float, y: float, left: int, top: int, width: int, height: int) -> tuple[int, int]:
    """Virtual-screen pixel -> SendInput ABSOLUTE 0..65535 coordinates."""

    def axis(value: float, origin: int, span: int) -> int:
        if span <= 1:
            return 0
        scaled = round((value - origin) * 65535 / (span - 1))
        return max(0, min(65535, int(scaled)))

    return axis(x, left, width), axis(y, top, height)


# Re-exported from act/keys.py so both `act.keys` and `act.win32` / `act.windows`
# expose the single authoritative Windows virtual-key table.
VK_NAMES: dict[str, int] = WIN_VK_CODES
EXTENDED_VKS: frozenset[int] = WIN_EXTENDED_VKS

BUTTON_DOWN = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}
BUTTON_UP = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}


class Win32Backend:
    """Win32 SendInput live input backend."""

    name = "sendinput"

    def __init__(
        self,
        *,
        user32=None,
        should_stop=None,
        char_delay_s: float | None = None,
        verify_delivery: bool | None = None,
    ) -> None:
        ensure_dpi_aware()
        self._user32 = user32 if user32 is not None else ctypes.WinDLL("user32", use_last_error=True)
        self._should_stop = should_stop
        self._char_delay_s = char_delay_s if char_delay_s is not None else (0.012 if user32 is None else 0.0)
        self._verify_delivery = bool(user32 is None) if verify_delivery is None else bool(verify_delivery)
        send_input = getattr(self._user32, "SendInput", None)
        if send_input is not None and hasattr(send_input, "argtypes"):
            send_input.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
            send_input.restype = wintypes.UINT

    def set_stop_check(self, fn) -> None:
        self._should_stop = fn

    def _dispatch(self, inputs: list[INPUT]) -> None:
        if not inputs:
            return
        array = (INPUT * len(inputs))(*inputs)
        sent = self._user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))
        if sent != len(inputs):
            err = ctypes.get_last_error() if hasattr(ctypes, "get_last_error") else 0
            raise OSError(
                err or 1,
                f"SendInput failed ({sent}/{len(inputs)} events); the target window may be elevated (UIPI)",
            )

    def _virtual_screen(self) -> tuple[int, int, int, int]:
        metrics = self._user32.GetSystemMetrics
        return (
            metrics(SM_XVIRTUALSCREEN),
            metrics(SM_YVIRTUALSCREEN),
            metrics(SM_CXVIRTUALSCREEN),
            metrics(SM_CYVIRTUALSCREEN),
        )

    def _move_inputs(self, x: float, y: float) -> list[INPUT]:
        left, top, width, height = self._virtual_screen()
        nx, ny = normalize_absolute(x, y, left, top, width, height)
        return [_mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)]

    def _vk_inputs(self, vk: int, up: bool) -> list[INPUT]:
        scan = int(self._user32.MapVirtualKeyW(vk, 0)) & 0xFF  # MAPVK_VK_TO_VSC
        flags = KEYEVENTF_KEYUP if up else 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        return [_key_input(vk=vk, scan=scan, flags=flags)]

    def _window_title(self, hwnd: int) -> str:
        get_len = getattr(self._user32, "GetWindowTextLengthW", None)
        get_text = getattr(self._user32, "GetWindowTextW", None)
        if get_len is None or get_text is None or not hwnd:
            return ""
        length = int(get_len(hwnd))
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        get_text(hwnd, buf, length + 1)
        return buf.value

    def _ensure_target_window_focused(self) -> None:
        """If VoxPilot's floating pill currently holds focus, return focus to the app beneath it."""
        get_fg = getattr(self._user32, "GetForegroundWindow", None)
        get_win = getattr(self._user32, "GetWindow", None)
        is_vis = getattr(self._user32, "IsWindowVisible", None)
        is_iconic = getattr(self._user32, "IsIconic", None)
        set_fg = getattr(self._user32, "SetForegroundWindow", None)
        if not all((get_fg, get_win, is_vis, set_fg)):
            return
        try:
            fg = int(get_fg())
            title = self._window_title(fg).strip().lower()
            if not title.startswith("voxpilot"):
                return
            # GW_HWNDNEXT = 2: walk Z-order below our floating top-most bar.
            nxt = int(get_win(fg, 2))
            seen = 0
            while nxt and seen < 64:
                seen += 1
                if is_vis(nxt) and (is_iconic is None or not is_iconic(nxt)):
                    t = self._window_title(nxt).strip()
                    tl = t.lower()
                    if t and not tl.startswith("voxpilot") and tl not in {"program manager", "windows input experience"}:
                        set_fg(nxt)
                        time.sleep(0.03)
                        return
                nxt = int(get_win(nxt, 2))
        except Exception:
            return

    def post(self, e: OSEvent) -> None:
        if e.kind == "sleep":
            time.sleep(e.ms / 1000.0)
            return
        if e.kind in {"mouse_move", "mouse_drag", "mouse_down", "mouse_up", "scroll"}:
            if e.kind == "scroll":
                self._ensure_target_window_focused()
                char_delay = float(getattr(self, "_char_delay_s", 0.0) or 0.0)
                if char_delay > 0:
                    if e.x is not None and e.y is not None:
                        self._dispatch(self._move_inputs(e.x, e.y))
                        time.sleep(0.015)
                    # Send wheel deltas in smooth chunks (<= 3 lines per SendInput) so
                    # Chromium/Edge/Electron pages never drop a single large wheel burst.
                    rem_y = int(e.dy or 0)
                    rem_x = int(e.dx or 0)
                    while rem_y != 0 or rem_x != 0:
                        step_y = max(-3, min(3, rem_y)) if rem_y else 0
                        step_x = max(-3, min(3, rem_x)) if rem_x else 0
                        wheel_inputs: list[INPUT] = []
                        if step_y:
                            wheel_inputs.append(_mouse_input(MOUSEEVENTF_WHEEL, data=_clamp_wheel(step_y)))
                            rem_y -= step_y
                        if step_x:
                            wheel_inputs.append(_mouse_input(MOUSEEVENTF_HWHEEL, data=_clamp_wheel(-step_x)))
                            rem_x -= step_x
                        self._dispatch(wheel_inputs)
                        if rem_y or rem_x:
                            time.sleep(0.012)
                    return
                inputs = self._move_inputs(e.x, e.y) if (e.x is not None and e.y is not None) else []
                if e.dy:
                    inputs.append(_mouse_input(MOUSEEVENTF_WHEEL, data=_clamp_wheel(e.dy)))
                if e.dx:
                    inputs.append(_mouse_input(MOUSEEVENTF_HWHEEL, data=_clamp_wheel(-e.dx)))
                self._dispatch(inputs)
                return
            inputs: list[INPUT] = []
            # Mouse down/up act at the cursor: position it first when
            # the event carries coordinates, matching QuartzBackend's placement.
            if e.x is not None and e.y is not None:
                inputs += self._move_inputs(e.x, e.y)
            if e.kind == "mouse_down":
                if e.button not in BUTTON_DOWN:
                    raise ValueError(f"unknown mouse button {e.button!r}")
                inputs.append(_mouse_input(BUTTON_DOWN[e.button]))
            elif e.kind == "mouse_up":
                if e.button not in BUTTON_UP:
                    raise ValueError(f"unknown mouse button {e.button!r}")
                inputs.append(_mouse_input(BUTTON_UP[e.button]))
            self._dispatch(inputs)
            if (
                e.kind == "mouse_move"
                and e.x is not None
                and e.y is not None
                and getattr(self, "_verify_delivery", False)
            ):
                self._verify_cursor_arrived(float(e.x), float(e.y))
            return
        if e.kind in {"key_down", "key_up"}:
            if e.kind == "key_down":
                self._ensure_target_window_focused()
            vk = VK_NAMES.get(e.key or "")  # already canonicalized by the parser
            if vk is None:
                raise ValueError(f"unavailable key on Windows: {e.key!r}")
            self._dispatch(self._vk_inputs(vk, up=e.kind == "key_up"))
            return
        if e.kind == "unicode":
            self._ensure_target_window_focused()
            get_fg = getattr(self._user32, "GetForegroundWindow", None)
            start_hwnd = 0
            if get_fg is not None:
                try:
                    start_hwnd = int(get_fg() or 0)
                except Exception:
                    start_hwnd = 0
            text = e.text or ""
            should_stop = getattr(self, "_should_stop", None)
            char_delay = float(getattr(self, "_char_delay_s", 0.0) or 0.0)
            for idx, ch in enumerate(text):
                if should_stop is not None and should_stop():
                    return
                # Mid-typing focus-change circuit breaker (Skydive DesktopEventSessionWindows):
                # if a popup or another window steals focus mid-string, abort immediately!
                if idx > 0 and start_hwnd and get_fg is not None:
                    try:
                        cur_hwnd = int(get_fg() or 0)
                        if cur_hwnd and cur_hwnd != start_hwnd:
                            raise OSError("Keyboard focus changed during input")
                    except OSError:
                        raise
                    except Exception:
                        pass
                units = ch.encode("utf-16-le")
                inputs = []
                for i in range(0, len(units), 2):
                    code_unit = units[i] | (units[i + 1] << 8)
                    inputs.append(_key_input(scan=code_unit, flags=KEYEVENTF_UNICODE))
                    inputs.append(_key_input(scan=code_unit, flags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
                self._dispatch(inputs)
                if char_delay > 0 and idx + 1 < len(text):
                    time.sleep(char_delay)
            return
        raise ValueError(f"unknown event kind {e.kind}")

    def _verify_cursor_arrived(self, target_x: float, target_y: float, *, tolerance_px: float = 36.0) -> None:
        """Verify Windows actually moved the cursor after SendInput (catches UIPI / clip rejection),
        and snap exact pixel coordinates if Windows mixed-DPI multi-monitor scaling shifted the first move."""
        get_pos = getattr(self._user32, "GetCursorPos", None)
        if get_pos is None:
            return
        pt = wintypes.POINT()
        try:
            ok = bool(get_pos(ctypes.byref(pt)))
        except Exception:
            return
        if not ok:
            return
        err_x = abs(pt.x - target_x)
        err_y = abs(pt.y - target_y)
        # Windows mixed-DPI multi-monitor quirk: a single absolute SendInput across monitors
        # with different DPI scales (e.g. 150% -> 100%) often lands at a scaled offset on the
        # first hop; SetCursorPos + a second SendInput snaps it to the exact physical pixel.
        if err_x > 2.0 or err_y > 2.0:
            set_pos = getattr(self._user32, "SetCursorPos", None)
            if set_pos is not None:
                try:
                    set_pos(int(round(target_x)), int(round(target_y)))
                except Exception:
                    pass
            try:
                self._dispatch(self._move_inputs(target_x, target_y))
            except Exception:
                pass
            try:
                if bool(get_pos(ctypes.byref(pt))):
                    err_x = abs(pt.x - target_x)
                    err_y = abs(pt.y - target_y)
            except Exception:
                return
        if err_x > tolerance_px or err_y > tolerance_px:
            # Brief 12ms settle retry before reporting unacknowledged movement.
            time.sleep(0.012)
            try:
                if bool(get_pos(ctypes.byref(pt))):
                    if abs(pt.x - target_x) > tolerance_px or abs(pt.y - target_y) > tolerance_px:
                        raise OSError(
                            f"Windows did not acknowledge pointer movement "
                            f"(expected ({int(target_x)},{int(target_y)}), got ({pt.x},{pt.y}))"
                        )
            except OSError:
                raise
            except Exception:
                return


_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020


def is_compact_voxpilot_dock_rect(rect: tuple[int, int, int, int]) -> bool:
    """True when a VoxPilot window rect matches the compact floating mic orb / reply overlay
    (width <= 640px and height <= 450px), as opposed to the expanded Settings / Onboarding dialog."""
    left, top, right, bottom = rect
    w = int(right) - int(left)
    h = int(bottom) - int(top)
    return 10 < w <= 640 and 10 < h <= 450


def _enum_voxpilot_windows_win32() -> list[tuple[int, tuple[int, int, int, int], int]]:
    """Return list of (hwnd, (left, top, right, bottom), ex_style) for visible non-overlay VoxPilot windows."""
    if sys.platform != "win32":
        return []
    found: list[tuple[int, tuple[int, int, int, int], int]] = []
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long

        def _cb(hwnd, _lp) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                    return True
                n = int(user32.GetWindowTextLengthW(hwnd))
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value.strip().lower()
                if title.startswith("voxpilot") and "overlay" not in title:
                    rc = wintypes.RECT()
                    if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                        w = int(rc.right) - int(rc.left)
                        h = int(rc.bottom) - int(rc.top)
                        if w > 10 and h > 10:
                            ex_style = int(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE))
                            found.append((int(hwnd), (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)), ex_style))
            except Exception:
                pass
            return True

        cb_ref = WNDENUMPROC(_cb)
        user32.EnumWindows(cb_ref, 0)
    except Exception:
        return []
    return found


def own_window_rects_win32(
    *,
    include_compact_dock: bool = False,
    include_transparent: bool = False,
) -> list[tuple[int, int, int, int]]:
    """Return global desktop pixel rects of blocking VoxPilot windows.

    By default skips click-through windows (`WS_EX_TRANSPARENT`) and the compact floating mic orb /
    translucent reply window (whose clicks pass through cleanly via `temporary_dock_click_through`),
    while continuing to protect expanded Settings / Onboarding dialogs from accidental AI clicks.
    """
    rects: list[tuple[int, int, int, int]] = []
    for _hwnd, rect, ex_style in _enum_voxpilot_windows_win32():
        if not include_transparent and (ex_style & _WS_EX_TRANSPARENT):
            continue
        if not include_compact_dock and is_compact_voxpilot_dock_rect(rect):
            continue
        rects.append(rect)
    return rects


def is_point_in_self_window(
    gx: float,
    gy: float,
    *,
    rects: list[tuple[int, int, int, int]] | None = None,
) -> bool:
    """Return True if global desktop point (gx, gy) lands inside a blocking VoxPilot dialog."""
    boxes = rects if rects is not None else own_window_rects_win32()
    for left, top, right, bottom in boxes:
        if left <= gx <= right and top <= gy <= bottom:
            return True
    return False


from contextlib import contextmanager


@contextmanager
def temporary_dock_click_through():
    """Momentarily ensure compact VoxPilot floating dock HWNDs have `WS_EX_TRANSPARENT`
    during an AI pointer action so clicks/drags targeting top-center webpage controls
    (like Download buttons) pass straight through without hiding or flickering the mic orb."""
    if sys.platform != "win32":
        yield
        return
    modified: list[tuple[int, int]] = []
    user32 = None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        for hwnd, rect, ex_style in _enum_voxpilot_windows_win32():
            if is_compact_voxpilot_dock_rect(rect) and not (ex_style & _WS_EX_TRANSPARENT):
                user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, ex_style | _WS_EX_TRANSPARENT)
                modified.append((hwnd, ex_style))
    except Exception:
        modified = []
    try:
        yield
    finally:
        if user32 is not None and modified:
            for hwnd, old_style in modified:
                try:
                    user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, old_style)
                except Exception:
                    pass


def foreground_app_name() -> str | None:
    """Return the active non-VoxPilot Windows app executable stem (e.g. 'chrome', 'WeChat')."""
    if sys.platform != "win32":
        return None
    try:
        from pathlib import Path

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None

        def _title(h) -> str:
            n = int(user32.GetWindowTextLengthW(h))
            if n <= 0:
                return ""
            b = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, b, n + 1)
            return b.value

        if _title(hwnd).strip().lower().startswith("voxpilot"):
            nxt = user32.GetWindow(hwnd, 2)
            seen = 0
            while nxt and seen < 64:
                seen += 1
                if user32.IsWindowVisible(nxt) and not user32.IsIconic(nxt):
                    t = _title(nxt).strip()
                    if t and not t.lower().startswith("voxpilot") and t.lower() not in {"program manager", "windows input experience"}:
                        hwnd = nxt
                        break
                nxt = user32.GetWindow(nxt, 2)

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return _title(hwnd).strip() or None
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            return _title(hwnd).strip() or None
        try:
            size = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).stem
        finally:
            kernel32.CloseHandle(handle)
        return _title(hwnd).strip() or None
    except Exception:
        return None


def foreground_window_snapshot() -> dict | None:
    """Return a lightweight identity snapshot of the active non-VoxPilot Windows foreground window.

    Used by NOCA Observation-Bound Preflight and Exact-Call Approval Lock to detect
    sudden focus hijacks, popups, or window geometry shifts between observation and click.
    Returns ``{"hwnd": int, "app": str, "title": str, "rect": [l, t, r, b], "is_self": bool}``
    on Windows, or ``None`` on other platforms / when unavailable.
    """
    if sys.platform != "win32":
        return None
    try:
        from pathlib import Path

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None

        def _title(h) -> str:
            n = int(user32.GetWindowTextLengthW(h))
            if n <= 0:
                return ""
            b = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, b, n + 1)
            return b.value.strip()

        title = _title(hwnd)
        is_self = title.lower().startswith("voxpilot")
        if is_self:
            nxt = user32.GetWindow(hwnd, 2)
            seen = 0
            while nxt and seen < 64:
                seen += 1
                if user32.IsWindowVisible(nxt) and not user32.IsIconic(nxt):
                    t = _title(nxt)
                    tl = t.lower()
                    if t and not tl.startswith("voxpilot") and tl not in {"program manager", "windows input experience"}:
                        hwnd = nxt
                        title = t
                        is_self = False
                        break
                nxt = user32.GetWindow(nxt, 2)

        app = ""
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            handle = kernel32.OpenProcess(0x1000, False, pid.value)
            if handle:
                try:
                    size = wintypes.DWORD(1024)
                    buf = ctypes.create_unicode_buffer(size.value)
                    if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                        app = Path(buf.value).stem
                finally:
                    kernel32.CloseHandle(handle)
        if not app:
            app = title

        rect_list: list[int] | None = None
        rc = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            rect_list = [int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)]

        return {
            "hwnd": int(hwnd),
            "app": app,
            "title": title[:160],
            "rect": rect_list,
            "is_self": bool(is_self or app.lower().startswith("voxpilot")),
        }
    except Exception:
        return None



def is_foreground_elevated() -> tuple[bool, str]:
    """Detect when the active Windows foreground window runs with Administrator (UAC)
    integrity while VoxPilot runs at normal privilege (UIPI blocks SendInput to it).

    Returns (True, app_name) only when target is elevated and current process is NOT.
    Uses explicit 64-bit ctypes signatures so it is safe in PyInstaller x64 builds.
    """
    if sys.platform != "win32":
        return False, ""
    try:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int

        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL

        TOKEN_QUERY = 0x0008
        TOKEN_ELEVATION = 20
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        def _proc_elevated(proc_handle) -> bool | None:
            tok = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(proc_handle, TOKEN_QUERY, ctypes.byref(tok)):
                return None
            try:
                elev = wintypes.DWORD(0)
                ret_len = wintypes.DWORD(0)
                if advapi32.GetTokenInformation(
                    tok, TOKEN_ELEVATION, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)
                ):
                    return bool(elev.value)
                return None
            finally:
                kernel32.CloseHandle(tok)

        # If VoxPilot itself is elevated, UIPI never blocks us.
        if _proc_elevated(kernel32.GetCurrentProcess()):
            return False, ""

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False, ""
        n = int(user32.GetWindowTextLengthW(hwnd))
        title = ""
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value.strip()
        if title.lower().startswith("voxpilot"):
            return False, ""

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False, ""
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not handle:
            # Access denied on a visible foreground process from normal integrity usually means elevated.
            return True, title or f"PID {pid.value}"
        try:
            elevated = _proc_elevated(handle)
            if elevated is True:
                return True, title or f"PID {pid.value}"
            return False, ""
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False, ""


# Backwards-compatible alias used by act/windows.py and existing tests.
WindowsBackend = Win32Backend

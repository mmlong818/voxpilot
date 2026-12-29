"""Display enumeration and cursor position: Quartz on macOS, Win32 on Windows."""
from __future__ import annotations

import sys

from .._win32 import ensure_dpi_aware
from ..types import DisplayGeometry


def _quartz():
    import Quartz  # noqa: N813

    return Quartz


def _list_displays_quartz() -> list[DisplayGeometry]:
    Q = _quartz()
    err, ids, count = Q.CGGetActiveDisplayList(16, None, None)
    if err:
        return []
    main = Q.CGMainDisplayID()
    out = []
    for did in list(ids)[:count]:
        b = Q.CGDisplayBounds(did)
        mode = Q.CGDisplayCopyDisplayMode(did)
        scale = 1.0
        if mode is not None and Q.CGDisplayModeGetWidth(mode):
            scale = Q.CGDisplayModeGetPixelWidth(mode) / Q.CGDisplayModeGetWidth(mode)
        out.append(
            DisplayGeometry(
                display_id=int(did),
                x=float(b.origin.x),
                y=float(b.origin.y),
                width_pt=float(b.size.width),
                height_pt=float(b.size.height),
                scale=float(scale),
                is_main=int(did) == int(main),
            )
        )
    out.sort(key=lambda d: (not d.is_main, d.x, d.y))
    return out


def _cursor_position_quartz() -> tuple[float, float]:
    Q = _quartz()
    p = Q.CGEventGetLocation(Q.CGEventCreate(None))
    return float(p.x), float(p.y)


def _list_displays_win32() -> list[DisplayGeometry]:
    from .displays_win import list_displays as _win_list

    return _win_list()


def _cursor_position_win32() -> tuple[float, float]:
    from .displays_win import cursor_position as _win_cursor

    return _win_cursor()


def list_displays() -> list[DisplayGeometry]:
    if sys.platform == "win32":
        return _list_displays_win32()
    return _list_displays_quartz()


def cursor_position() -> tuple[float, float]:
    if sys.platform == "win32":
        return _cursor_position_win32()
    return _cursor_position_quartz()


def display_at(x: float, y: float, displays: list[DisplayGeometry] | None = None) -> DisplayGeometry | None:
    for d in displays or list_displays():
        if d.x <= x < d.x + d.width_pt and d.y <= y < d.y + d.height_pt:
            return d
    return None


def display_for_rect(
    rect: tuple[float, float, float, float] | list[float] | None,
    displays: list[DisplayGeometry] | None = None,
) -> DisplayGeometry | None:
    """Return the display covering the largest area (or center) of window rect `[l, t, r, b]`."""
    if not rect or len(rect) != 4:
        return None
    dlist = displays if displays is not None else list_displays()
    if not dlist:
        return None
    l, t, r, b = float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])
    if r <= l or b <= t:
        return None
    cx, cy = (l + r) * 0.5, (t + b) * 0.5
    direct = display_at(cx, cy, dlist)
    if direct is not None:
        return direct
    best: tuple[float, DisplayGeometry] | None = None
    for d in dlist:
        ix0, iy0 = max(l, d.x), max(t, d.y)
        ix1, iy1 = min(r, d.x + d.width_pt), min(b, d.y + d.height_pt)
        area = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
        if area > 0 and (best is None or area > best[0]):
            best = (area, d)
    return best[1] if best is not None else None


def pick_display(index: int = 0) -> DisplayGeometry:
    """index 0 = display under the cursor; 1..N = sorted list (main first)."""
    displays = list_displays()
    if not displays:
        raise RuntimeError("no active display: the screen is asleep or locked, wake it and retry")
    if index > 0:
        return displays[min(index, len(displays)) - 1]
    x, y = cursor_position()
    return display_at(x, y, displays) or displays[0]


def pick_active_display(
    index: int = 0,
    *,
    fg_rect: tuple[float, float, float, float] | list[float] | None = None,
    displays: list[DisplayGeometry] | None = None,
    cursor_pos: tuple[float, float] | None = None,
) -> DisplayGeometry:
    """Pick the active monitor for multi-monitor sessions.

    - `index > 0`: pinned 1-based display index (or matching `display_id`).
    - `index == 0` (auto): follow the active non-VoxPilot foreground window's monitor first,
      falling back to the monitor under the cursor, then the primary display.
    """
    dlist = displays if displays is not None else list_displays()
    if not dlist:
        raise RuntimeError("no active display: the screen is asleep or locked, wake it and retry")
    if index > 0:
        by_id = next((d for d in dlist if d.display_id == index), None)
        if by_id is not None:
            return by_id
        return dlist[min(index, len(dlist)) - 1]
    if fg_rect is not None:
        by_fg = display_for_rect(fg_rect, dlist)
        if by_fg is not None:
            return by_fg
    try:
        cx, cy = cursor_pos if cursor_pos is not None else cursor_position()
        by_cur = display_at(cx, cy, dlist)
        if by_cur is not None:
            return by_cur
    except Exception:
        pass
    return dlist[0]

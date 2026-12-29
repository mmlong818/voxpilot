"""Accessibility (AX / UI Automation) helpers: read the element under a point, press it.

macOS uses ApplicationServices (AXUIElement) and needs Accessibility permission.
Windows uses UI Automation (IUIAutomation via comtypes, with optional uiautomation
fallback). All calls fail soft (return [] / False) so the agent keeps working from
pixels when accessibility APIs are unavailable.
"""
from __future__ import annotations

import sys
import threading
from ctypes import wintypes
from dataclasses import dataclass

# Windows UIA_*ControlTypeId -> normalized role name.
UIA_CONTROL_TYPES: dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
    50039: "SemanticZoom",
    50040: "AppBar",
}

UIA_INVOKE_PATTERN_ID = 10000
UIA_VALUE_PATTERN_ID = 10002
UIA_EXPAND_COLLAPSE_PATTERN_ID = 10005
UIA_SELECTION_ITEM_PATTERN_ID = 10010
UIA_TOGGLE_PATTERN_ID = 10015
UIA_WINDOW_CONTROL_TYPE_ID = 50032

_CLSID_CUIAUTOMATION = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
_uia_tls = threading.local()


@dataclass
class AXElement:
    role: str = ""
    title: str = ""
    description: str = ""
    value: str = ""
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    ref: object = None

    def label(self) -> str:
        name = self.title or self.description or self.value
        name = (name or "").replace("\n", " ")[:60]
        role = self.role.removeprefix("AX").removeprefix("UIA_") or "element"
        return f"{role} {name!r}".strip()


# ----------------------------------------------------------------------- macOS
def _attr(AS, elem, name):
    try:
        err, val = AS.AXUIElementCopyAttributeValue(elem, name, None)
    except Exception:
        return None
    return val if err == 0 else None


def _describe_macos(AS, elem) -> AXElement:
    out = AXElement(ref=elem)
    for field, attr in (("role", "AXRole"), ("title", "AXTitle"), ("description", "AXDescription"), ("value", "AXValue")):
        v = _attr(AS, elem, attr)
        if isinstance(v, (str, int, float)):
            setattr(out, field, str(v))
    pos = _attr(AS, elem, "AXPosition")
    size = _attr(AS, elem, "AXSize")
    try:
        if pos is not None:
            ok, p = AS.AXValueGetValue(pos, AS.kAXValueCGPointType, None)
            if ok:
                out.x, out.y = float(p.x), float(p.y)
        if size is not None:
            ok, s = AS.AXValueGetValue(size, AS.kAXValueCGSizeType, None)
            if ok:
                out.w, out.h = float(s.width), float(s.height)
    except Exception:
        pass
    return out


def _element_chain_macos(gx: float, gy: float, depth: int = 4) -> list[AXElement]:
    try:
        import ApplicationServices as AS
    except Exception:
        return []
    try:
        system = AS.AXUIElementCreateSystemWide()
        err, elem = AS.AXUIElementCopyElementAtPosition(system, gx, gy, None)
    except Exception:
        return []
    if err != 0 or elem is None:
        return []
    chain = [_describe_macos(AS, elem)]
    cur = elem
    for _ in range(depth):
        cur = _attr(AS, cur, "AXParent")
        if cur is None:
            break
        d = _describe_macos(AS, cur)
        if d.role in {"AXApplication"}:
            break
        chain.append(d)
    return chain


def _press_macos(element: AXElement) -> bool:
    try:
        import ApplicationServices as AS

        return AS.AXUIElementPerformAction(element.ref, "AXPress") == 0
    except Exception:
        return False


def _is_trusted_macos() -> bool:
    try:
        import ApplicationServices as AS

        return bool(AS.AXIsProcessTrusted())
    except Exception:
        return False


# --------------------------------------------------------------------- Windows
def uia_role(control_type: int | str | None) -> str:
    """Map a UIA ControlTypeId (or string name) to a readable role name."""
    if isinstance(control_type, int):
        return UIA_CONTROL_TYPES.get(control_type, f"Control({control_type})")
    if isinstance(control_type, str) and control_type.strip():
        return control_type.strip().removesuffix("Control")
    return ""


def _is_null_com(ptr) -> bool:
    """True when `ptr` is None or a ctypes/comtypes NULL COM pointer (`bool(ptr) is False`).

    In `comtypes`, COM methods like `GetFirstChildElement`, `GetNextSiblingElement`,
    `GetParentElement`, and `GetCurrentPattern` return a typed NULL `POINTER(...)`
    object where `ptr is None` is False, `bool(ptr)` is False, and accessing ANY
    property or method raises `ValueError: NULL COM pointer access`.
    """
    if ptr is None:
        return True
    try:
        return not bool(ptr)
    except Exception:
        return False


def _uia_client():
    """Return a thread-local (IUIAutomation, UIAutomationClient module) pair, or None."""
    cached = getattr(_uia_tls, "client", None)
    if cached is not None and not _is_null_com(cached[0]):
        return cached
    try:
        import comtypes
        import comtypes.client

        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
        client = comtypes.client.CreateObject(
            _CLSID_CUIAUTOMATION,
            interface=uia_mod.IUIAutomation,
        )
        if _is_null_com(client):
            return None
        _uia_tls.client = (client, uia_mod)
        return _uia_tls.client
    except Exception:
        return None


def _read_uia_rect(elem) -> tuple[float, float, float, float]:
    if _is_null_com(elem):
        return 0.0, 0.0, 0.0, 0.0
    try:
        rect = getattr(elem, "CurrentBoundingRectangle", None)
        if rect is None:
            rect = getattr(elem, "BoundingRectangle", None)
        if rect is None:
            return 0.0, 0.0, 0.0, 0.0
        if hasattr(rect, "left"):
            left, top, right, bottom = float(rect.left), float(rect.top), float(rect.right), float(rect.bottom)
        else:
            left, top, right, bottom = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
        return left, top, max(0.0, right - left), max(0.0, bottom - top)
    except Exception:
        return 0.0, 0.0, 0.0, 0.0


def _read_uia_value(elem, uia_mod=None) -> str:
    """Read ValuePattern.CurrentValue when available. Never called on password fields."""
    if _is_null_com(elem):
        return ""
    try:
        getter = getattr(elem, "GetCurrentPattern", None)
        if getter is None:
            return ""
        pattern = getter(UIA_VALUE_PATTERN_ID)
        if _is_null_com(pattern):
            return ""
        if uia_mod is not None and hasattr(pattern, "QueryInterface") and hasattr(uia_mod, "IUIAutomationValuePattern"):
            pattern = pattern.QueryInterface(uia_mod.IUIAutomationValuePattern)
            if _is_null_com(pattern):
                return ""
        val = getattr(pattern, "CurrentValue", None)
        return str(val) if isinstance(val, (str, int, float)) else ""
    except Exception:
        return ""


def _describe_uia(elem, uia_mod=None) -> AXElement:
    if _is_null_com(elem):
        return AXElement()
    out = AXElement(ref=elem)
    try:
        ctype = getattr(elem, "CurrentControlType", None)
        if ctype is None:
            ctype = getattr(elem, "ControlType", None)
        out.role = uia_role(ctype)
    except Exception:
        pass
    try:
        name = getattr(elem, "CurrentName", None)
        if name is None:
            name = getattr(elem, "Name", None)
        if isinstance(name, str):
            out.title = name
    except Exception:
        pass
    try:
        desc = getattr(elem, "CurrentHelpText", None) or getattr(elem, "CurrentAutomationId", None)
        if not desc:
            desc = getattr(elem, "HelpText", None) or getattr(elem, "AutomationId", None)
        if isinstance(desc, str):
            out.description = desc
    except Exception:
        pass
    is_password = False
    try:
        is_password = bool(getattr(elem, "CurrentIsPassword", False) or getattr(elem, "IsPassword", False))
    except Exception:
        is_password = False
    if not is_password:
        out.value = _read_uia_value(elem, uia_mod)
    out.x, out.y, out.w, out.h = _read_uia_rect(elem)
    return out


def _element_chain_uia(gx: float, gy: float, depth: int = 4, *, client=None, uia_mod=None) -> list[AXElement]:
    if client is None:
        pair = _uia_client()
        if pair is None:
            return _element_chain_uiautomation_pkg(gx, gy, depth)
        client, uia_mod = pair
    if _is_null_com(client):
        return []
    try:
        pt = wintypes.POINT(int(round(gx)), int(round(gy)))
        elem = client.ElementFromPoint(pt)
    except Exception:
        return []
    if _is_null_com(elem):
        return []
    chain = [_describe_uia(elem, uia_mod)]
    try:
        walker = getattr(client, "ControlViewWalker", None)
    except Exception:
        walker = None
    if _is_null_com(walker):
        return chain
    root = None
    try:
        get_root = getattr(client, "GetRootElement", None)
        root = get_root() if callable(get_root) else None
    except Exception:
        root = None
    if _is_null_com(root):
        root = None
    cur = elem
    for _ in range(depth):
        try:
            parent = walker.GetParentElement(cur)
        except Exception:
            break
        if _is_null_com(parent):
            break
        if root is not None:
            try:
                compare = getattr(client, "CompareElements", None)
                if callable(compare) and compare(parent, root):
                    break
            except Exception:
                pass
        described = _describe_uia(parent, uia_mod)
        chain.append(described)
        if described.role == "Window":
            break
        cur = parent
    return chain


def _element_chain_uiautomation_pkg(gx: float, gy: float, depth: int = 4) -> list[AXElement]:
    """Optional fallback when `uiautomation` is installed instead of `comtypes`."""
    try:
        import uiautomation as auto
    except Exception:
        return []
    try:
        ctrl = auto.ControlFromPoint(int(round(gx)), int(round(gy)))
    except Exception:
        return []
    if _is_null_com(ctrl):
        return []
    chain = [_describe_uia(ctrl)]
    cur = ctrl
    for _ in range(depth):
        try:
            parent = cur.GetParentControl()
        except Exception:
            break
        if _is_null_com(parent):
            break
        described = _describe_uia(parent)
        if described.role == "Pane" and described.title.lower() == "desktop 1":
            break
        chain.append(described)
        if described.role == "Window":
            break
        cur = parent
    return chain


def _query_pattern(elem, pattern_id: int, iface_name: str, uia_mod=None):
    if _is_null_com(elem):
        return None
    try:
        getter = getattr(elem, "GetCurrentPattern", None)
    except Exception:
        return None
    if getter is None:
        return None
    try:
        pat = getter(pattern_id)
    except Exception:
        return None
    if _is_null_com(pat):
        return None
    if uia_mod is not None and hasattr(pat, "QueryInterface") and hasattr(uia_mod, iface_name):
        try:
            pat = pat.QueryInterface(getattr(uia_mod, iface_name))
        except Exception:
            return None
    return None if _is_null_com(pat) else pat


def _press_uia(element: AXElement, *, uia_mod=None) -> bool:
    """Invoke/toggle/select/focus a Windows UI Automation element. True on success."""
    ref = element.ref
    if _is_null_com(ref):
        return False
    if uia_mod is None:
        pair = getattr(_uia_tls, "client", None)
        if pair is not None:
            uia_mod = pair[1]
    for pattern_id, iface_name, method_name in (
        (UIA_INVOKE_PATTERN_ID, "IUIAutomationInvokePattern", "Invoke"),
        (UIA_TOGGLE_PATTERN_ID, "IUIAutomationTogglePattern", "Toggle"),
        (UIA_SELECTION_ITEM_PATTERN_ID, "IUIAutomationSelectionItemPattern", "Select"),
    ):
        pat = _query_pattern(ref, pattern_id, iface_name, uia_mod)
        method = getattr(pat, method_name, None) if not _is_null_com(pat) else None
        if callable(method):
            try:
                method()
                return True
            except Exception:
                pass
    pat = _query_pattern(ref, UIA_EXPAND_COLLAPSE_PATTERN_ID, "IUIAutomationExpandCollapsePattern", uia_mod)
    if not _is_null_com(pat):
        expand = getattr(pat, "Expand", None)
        if callable(expand):
            try:
                expand()
                return True
            except Exception:
                pass
    try:
        set_focus = getattr(ref, "SetFocus", None)
        if callable(set_focus):
            set_focus()
            return True
    except Exception:
        pass
    return False


def _is_trusted_uia() -> bool:
    """Windows UI Automation needs no TCC grant; return True when a UIA backend loads."""
    if _uia_client() is not None:
        return True
    try:
        import uiautomation  # noqa: F401

        return True
    except Exception:
        return False


_ACTIONABLE_UIA_ROLES = frozenset({
    "Button",
    "CheckBox",
    "ComboBox",
    "Edit",
    "Hyperlink",
    "ListItem",
    "MenuItem",
    "RadioButton",
    "Slider",
    "Spinner",
    "SplitButton",
    "TabItem",
    "TreeItem",
})


def _display_bounds(display) -> tuple[float, float, float, float] | None:
    if display is None:
        return None
    dw = float(getattr(display, "width_pt", 0.0) or getattr(display, "width", 0.0) or 0.0)
    dh = float(getattr(display, "height_pt", 0.0) or getattr(display, "height", 0.0) or 0.0)
    if dw <= 0 or dh <= 0:
        return None
    ox = float(getattr(display, "x", getattr(display, "left", 0.0)) or 0.0)
    oy = float(getattr(display, "y", getattr(display, "top", 0.0)) or 0.0)
    return ox, oy, dw, dh


def _global_rect_to_frame(
    x: float,
    y: float,
    w: float,
    h: float,
    frame_w: int,
    frame_h: int,
    display=None,
) -> tuple[int, int, int, int] | None:
    """Map global desktop coordinates into frame pixel coordinates."""
    if w <= 0 or h <= 0 or frame_w <= 0 or frame_h <= 0:
        return None
    bounds = _display_bounds(display)
    if bounds is not None:
        ox, oy, dw, dh = bounds
        fx = int(round((x - ox) * frame_w / dw))
        fy = int(round((y - oy) * frame_h / dh))
        fw = int(round(w * frame_w / dw))
        fh = int(round(h * frame_h / dh))
    else:
        fx, fy, fw, fh = int(round(x)), int(round(y)), int(round(w)), int(round(h))
    if fw <= 1 or fh <= 1:
        return None
    cx, cy = fx + fw // 2, fy + fh // 2
    if not (0 <= cx < frame_w and 0 <= cy < frame_h):
        return None
    return max(0, fx), max(0, fy), min(frame_w - max(0, fx), fw), min(frame_h - max(0, fy), fh)


def _set_value_uia(element: AXElement, text: str, *, uia_mod=None) -> bool:
    """Set text directly via Windows UIA ValuePattern (background-safe, no mouse hijack)."""
    ref = element.ref
    if _is_null_com(ref):
        return False
    if uia_mod is None:
        pair = getattr(_uia_tls, "client", None)
        if pair is not None:
            uia_mod = pair[1]
    pat = _query_pattern(ref, UIA_VALUE_PATTERN_ID, "IUIAutomationValuePattern", uia_mod)
    setter = getattr(pat, "SetValue", None) if not _is_null_com(pat) else None
    if callable(setter):
        try:
            setter(str(text))
            return True
        except Exception:
            return False
    return False


def _is_self_window_win32(hwnd: int) -> bool:
    """True when `hwnd` belongs to VoxPilot itself (floating pill / settings window)."""
    if not hwnd or sys.platform != "win32":
        return False
    try:
        import ctypes
        import os

        user32 = ctypes.windll.user32
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value and pid.value == os.getpid():
            return True
        title_buf = ctypes.create_unicode_buffer(128)
        if user32.GetWindowTextW(hwnd, title_buf, 128):
            title = title_buf.value.strip().lower()
            if title == "voxpilot" or title.startswith("voxpilot "):
                return True
        from .win32 import foreground_app_name

        app = (foreground_app_name() or "").strip().lower()
        if app in {"voxpilot", "voxpilot-desktop", "voxpilot.exe", "voxpilot-desktop.exe"}:
            return True
    except Exception:
        pass
    return False


def _target_foreground_hwnd_win32(skip_self: bool = True) -> int:
    """Return the active foreground HWND, walking Z-order beneath VoxPilot's floating bar if needed."""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd or not skip_self or not _is_self_window_win32(hwnd):
            return hwnd
        # Walk Z-order below VoxPilot's floating pill to reach the real target app window.
        nxt = int(user32.GetWindow(hwnd, 2) or 0)  # GW_HWNDNEXT = 2
        seen = 0
        while nxt and seen < 64:
            seen += 1
            if user32.IsWindowVisible(nxt) and not user32.IsIconic(nxt) and not _is_self_window_win32(nxt):
                title_buf = ctypes.create_unicode_buffer(128)
                if user32.GetWindowTextW(nxt, title_buf, 128):
                    title = title_buf.value.strip().lower()
                    if title and title not in {"program manager", "windows input experience"}:
                        return nxt
            nxt = int(user32.GetWindow(nxt, 2) or 0)
        return 0
    except Exception:
        return 0


def foreground_elements(
    frame_w: int,
    frame_h: int,
    display=None,
    *,
    max_elements: int = 80,
    time_budget_s: float = 0.18,
    skip_self: bool = True,
    client=None,
    uia_mod=None,
) -> tuple[list[dict], list[tuple[int, int, int, int]]]:
    """Scan the Windows foreground window via UIA into numbered controls + password rects.

    Returns `(elements, password_rects)` in frame pixel coordinates.
    Fails soft (`([], [])`) on non-Windows or when UIA is unavailable.
    """
    if sys.platform != "win32" and client is None:
        return [], []
    if client is None:
        pair = _uia_client()
        if pair is None:
            return [], []
        client, uia_mod = pair
    if _is_null_com(client):
        return [], []
    import time as _time

    deadline = _time.monotonic() + max(0.02, time_budget_s)
    root = None
    try:
        if sys.platform == "win32":
            hwnd = _target_foreground_hwnd_win32(skip_self=skip_self)
            if not hwnd and skip_self:
                return [], []
            if hwnd and hasattr(client, "ElementFromHandle"):
                root = client.ElementFromHandle(hwnd)
        if _is_null_com(root) and hasattr(client, "GetFocusedElement"):
            root = client.GetFocusedElement()
    except Exception:
        root = None
    if _is_null_com(root):
        return [], []

    try:
        walker = getattr(client, "ControlViewWalker", None)
    except Exception:
        walker = None
    if _is_null_com(walker):
        return [], []

    elements: list[dict] = []
    password_rects: list[tuple[int, int, int, int]] = []
    queue = [root]
    visited = 0
    max_visit = 360

    while queue and len(elements) < max_elements and visited < max_visit and _time.monotonic() < deadline:
        node = queue.pop(0)
        if _is_null_com(node):
            continue
        visited += 1
        try:
            is_offscreen = bool(getattr(node, "CurrentIsOffscreen", False))
        except Exception:
            is_offscreen = False
        if not is_offscreen:
            is_pwd = False
            try:
                is_pwd = bool(getattr(node, "CurrentIsPassword", False) or getattr(node, "IsPassword", False))
            except Exception:
                is_pwd = False
            desc = _describe_uia(node, uia_mod)
            mapped = _global_rect_to_frame(desc.x, desc.y, desc.w, desc.h, frame_w, frame_h, display)
            if mapped is not None:
                fx, fy, fw, fh = mapped
                if is_pwd:
                    password_rects.append((fx, fy, fw, fh))
                elif desc.role in _ACTIONABLE_UIA_ROLES and (desc.title or desc.description or desc.role == "Edit"):
                    item: dict = {
                        "n": len(elements) + 1,
                        "role": f"AX{desc.role}" if not desc.role.startswith("AX") else desc.role,
                        "x": fx,
                        "y": fy,
                        "w": fw,
                        "h": fh,
                    }
                    if desc.title:
                        item["title"] = desc.title[:120]
                    if desc.description:
                        item["label"] = desc.description[:120]
                    if desc.value:
                        item["value"] = desc.value[:120]
                    try:
                        if getattr(node, "CurrentIsEnabled", True) is False:
                            item["enabled"] = False
                    except Exception:
                        pass
                    elements.append(item)
        try:
            child = walker.GetFirstChildElement(node)
            siblings = 0
            while not _is_null_com(child) and siblings < 64 and visited + len(queue) < max_visit:
                queue.append(child)
                siblings += 1
                child = walker.GetNextSiblingElement(child)
        except Exception:
            pass
    return elements, password_rects


def password_rects(frame_w: int, frame_h: int, display=None, *, time_budget_s: float = 0.08) -> list[tuple[int, int, int, int]]:
    """Return frame-pixel bounding boxes `(x, y, w, h)` of visible password inputs in the foreground window."""
    if sys.platform != "win32":
        return []
    _, pwd = foreground_elements(frame_w, frame_h, display, max_elements=1, time_budget_s=time_budget_s, skip_self=False)
    return pwd


def cursor_element_hint(display=None, frame_w: int = 0, frame_h: int = 0) -> dict | None:
    """Return the user's current pointer position and the UI element directly under it ("指哪说哪")."""
    if sys.platform != "win32":
        return None
    try:
        from ..capture.displays import cursor_position

        gx, gy = cursor_position()
    except Exception:
        return None
    hint: dict = {"x": int(round(gx)), "y": int(round(gy))}
    bounds = _display_bounds(display)
    if bounds is not None and frame_w > 0 and frame_h > 0:
        ox, oy, dw, dh = bounds
        hint["frame_x"] = int(round((gx - ox) * frame_w / dw))
        hint["frame_y"] = int(round((gy - oy) * frame_h / dh))
    chain = element_chain(gx, gy, depth=2)
    if chain:
        top = chain[0]
        hint["element"] = top.label()
        if top.role:
            hint["role"] = top.role
        if top.title:
            hint["title"] = top.title[:80]
    return hint


# ------------------------------------------------------------------ public API
def element_chain(gx: float, gy: float, depth: int = 4) -> list[AXElement]:
    """The element at a global point plus up to `depth` ancestors."""
    if sys.platform == "win32":
        return _element_chain_uia(gx, gy, depth)
    return _element_chain_macos(gx, gy, depth)


def press(element: AXElement) -> bool:
    """Press/invoke the element (live mode only). True on success."""
    if sys.platform == "win32":
        return _press_uia(element)
    return _press_macos(element)


def set_value(element: AXElement, text: str) -> bool:
    """Set text value directly via UI Automation ValuePattern (Windows background mode)."""
    if sys.platform == "win32":
        return _set_value_uia(element, text)
    return False


def is_trusted() -> bool:
    if sys.platform == "win32":
        return _is_trusted_uia()
    return _is_trusted_macos()

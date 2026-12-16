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


def _uia_client():
    """Return a thread-local (IUIAutomation, UIAutomationClient module) pair, or None."""
    cached = getattr(_uia_tls, "client", None)
    if cached is not None:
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
        _uia_tls.client = (client, uia_mod)
        return _uia_tls.client
    except Exception:
        return None


def _read_uia_rect(elem) -> tuple[float, float, float, float]:
    rect = getattr(elem, "CurrentBoundingRectangle", None)
    if rect is None:
        rect = getattr(elem, "BoundingRectangle", None)
    if rect is None:
        return 0.0, 0.0, 0.0, 0.0
    try:
        if hasattr(rect, "left"):
            left, top, right, bottom = float(rect.left), float(rect.top), float(rect.right), float(rect.bottom)
        else:
            left, top, right, bottom = (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))
        return left, top, max(0.0, right - left), max(0.0, bottom - top)
    except Exception:
        return 0.0, 0.0, 0.0, 0.0


def _read_uia_value(elem, uia_mod=None) -> str:
    """Read ValuePattern.CurrentValue when available. Never called on password fields."""
    try:
        getter = getattr(elem, "GetCurrentPattern", None)
        if getter is None:
            return ""
        pattern = getter(UIA_VALUE_PATTERN_ID)
        if pattern is None:
            return ""
        if uia_mod is not None and hasattr(pattern, "QueryInterface") and hasattr(uia_mod, "IUIAutomationValuePattern"):
            pattern = pattern.QueryInterface(uia_mod.IUIAutomationValuePattern)
        val = getattr(pattern, "CurrentValue", None)
        return str(val) if isinstance(val, (str, int, float)) else ""
    except Exception:
        return ""


def _describe_uia(elem, uia_mod=None) -> AXElement:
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
    try:
        pt = wintypes.POINT(int(round(gx)), int(round(gy)))
        elem = client.ElementFromPoint(pt)
    except Exception:
        return []
    if elem is None:
        return []
    chain = [_describe_uia(elem, uia_mod)]
    walker = getattr(client, "ControlViewWalker", None)
    if walker is None:
        return chain
    root = None
    try:
        get_root = getattr(client, "GetRootElement", None)
        root = get_root() if callable(get_root) else None
    except Exception:
        root = None
    cur = elem
    for _ in range(depth):
        try:
            parent = walker.GetParentElement(cur)
        except Exception:
            break
        if parent is None:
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
    if ctrl is None:
        return []
    chain = [_describe_uia(ctrl)]
    cur = ctrl
    for _ in range(depth):
        try:
            parent = cur.GetParentControl()
        except Exception:
            break
        if parent is None:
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
    getter = getattr(elem, "GetCurrentPattern", None)
    if getter is None:
        return None
    try:
        pat = getter(pattern_id)
    except Exception:
        return None
    if pat is None:
        return None
    if uia_mod is not None and hasattr(pat, "QueryInterface") and hasattr(uia_mod, iface_name):
        try:
            pat = pat.QueryInterface(getattr(uia_mod, iface_name))
        except Exception:
            pass
    return pat


def _press_uia(element: AXElement, *, uia_mod=None) -> bool:
    """Invoke/toggle/select/focus a Windows UI Automation element. True on success."""
    ref = element.ref
    if ref is None:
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
        method = getattr(pat, method_name, None) if pat is not None else None
        if callable(method):
            try:
                method()
                return True
            except Exception:
                pass
    pat = _query_pattern(ref, UIA_EXPAND_COLLAPSE_PATTERN_ID, "IUIAutomationExpandCollapsePattern", uia_mod)
    if pat is not None:
        expand = getattr(pat, "Expand", None)
        if callable(expand):
            try:
                expand()
                return True
            except Exception:
                pass
    set_focus = getattr(ref, "SetFocus", None)
    if callable(set_focus):
        try:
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


def is_trusted() -> bool:
    if sys.platform == "win32":
        return _is_trusted_uia()
    return _is_trusted_macos()

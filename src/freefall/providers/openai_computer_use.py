"""OpenAI Responses API native `computer` tool adapter (GPT-6.1 Terra / GPT-5.4+).

Translates OpenAI GA `computer_call` items (single or batched `actions`) and
hybrid helper function calls (`open_app`, `close_app`) directly into VoxPilot's
canonical line-command grammar so SafetyGate, NOCA reconciliation, Win32
SendInput / multi-DPI mapping, App Cage, and audit logs apply identically.
"""
from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

from ..act.keys import MODIFIERS, normalize_key
from ..commands import Command, parse_line, quote

_MAX_DRAG_WAYPOINTS = 8

OPENAI_COMPUTER_TOOLS: tuple[dict[str, Any], ...] = (
    {"type": "computer"},
    {
        "type": "function",
        "name": "open_app",
        "description": (
            "Launch or bring forward a locally installed application, system URI, folder path, "
            "or https URL immediately (faster and more reliable than clicking taskbar or Start menu)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "App name (e.g. '计算器', '记事本', '微信', 'Edge'), folder path, or https URL.",
                }
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "close_app",
        "description": (
            "Instantly close the active tab ('tab'), active foreground window ('window'), or a named "
            "application (set quit_tray=true to exit a background or system-tray resident app)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "'tab', 'window', or application name such as '网易云音乐'.",
                },
                "quit_tray": {
                    "type": "boolean",
                    "description": "Set true to completely quit a background/system-tray app.",
                },
            },
            "required": ["target"],
            "additionalProperties": False,
        },
    },
)

_OPENAI_KEY_ALIASES: dict[str, str] = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "control_l": "ctrl",
    "control_r": "ctrl",
    "alt": "alt",
    "option": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "shift": "shift",
    "shift_l": "shift",
    "shift_r": "shift",
    "enter": "return",
    "return": "return",
    "kp_enter": "return",
    "esc": "escape",
    "escape": "escape",
    "backspace": "backspace",
    "bksp": "backspace",
    "back": "backspace",
    "delete": "forwarddelete",
    "del": "forwarddelete",
    "forwarddelete": "forwarddelete",
    "space": "space",
    "spacebar": "space",
    "tab": "tab",
    "up": "up",
    "arrowup": "up",
    "down": "down",
    "arrowdown": "down",
    "left": "left",
    "arrowleft": "left",
    "right": "right",
    "arrowright": "right",
    "pageup": "pageup",
    "page_up": "pageup",
    "pgup": "pageup",
    "prior": "pageup",
    "pagedown": "pagedown",
    "page_down": "pagedown",
    "pgdn": "pagedown",
    "next": "pagedown",
    "home": "home",
    "end": "end",
    "capslock": "capslock",
    "caps_lock": "capslock",
    "plus": "+",
    "minus": "-",
    "equal": "=",
    "equals": "=",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "backslash": "\\",
    "semicolon": ";",
    "quote": "'",
    "apostrophe": "'",
    "grave": "`",
    "backtick": "`",
    "bracketleft": "[",
    "bracketright": "]",
}

_META_KEYS = frozenset({"meta", "cmd", "command", "super", "super_l", "super_r", "win", "windows", "lwin", "rwin", "os"})


def supports_native_computer_tool(model: str, base_url: str = "https://api.openai.com/v1") -> bool:
    """True when `model` + `base_url` target OpenAI's official GA `computer` tool."""
    host = (urlparse(base_url or "https://api.openai.com/v1").hostname or "").strip().lower()
    if host and host != "api.openai.com":
        return False
    m = (model or "").strip().lower()
    if not m:
        return False
    if any(skip in m for skip in ("realtime", "live", "transcribe", "tts", "whisper", "embedding", "luna", "mini", "nano")):
        return False
    return (
        m.startswith(("gpt-6.1", "gpt-6.2", "gpt-6.3", "gpt-5.4", "gpt-5.5", "gpt-5.6"))
        or any(tok in m for tok in ("terra", "sol", "astra", "computer-use"))
    )


def normalize_openai_key(raw: str, *, platform: str | None = None) -> str | None:
    """Map an OpenAI `computer` tool key name (e.g. 'CTRL', 'META', 'ENTER') to a VoxPilot key token."""
    if not isinstance(raw, str):
        return None
    if raw == " ":
        return "space"
    k = raw.strip().lower()
    if not k:
        return None
    plat = sys.platform if platform is None else platform
    if k in _META_KEYS:
        return "win" if plat == "win32" else "cmd"
    if k in _OPENAI_KEY_ALIASES:
        return _OPENAI_KEY_ALIASES[k]
    if len(k) == 1:
        return k if normalize_key(k) is not None else None
    canon = normalize_key(k)
    return canon


def _clamp_xy(x: Any, y: Any, width: int, height: int) -> tuple[int, int]:
    w = max(1, int(width))
    h = max(1, int(height))
    ix = max(0, min(w - 1, round(float(x))))
    iy = max(0, min(h - 1, round(float(y))))
    return ix, iy


def _is_modifier_token(token: str) -> bool:
    canon = normalize_key(token)
    return canon in MODIFIERS if canon is not None else False


def computer_action_to_lines(
    action: Mapping[str, Any],
    *,
    width: int,
    height: int,
    platform: str | None = None,
) -> list[str]:
    """Translate one OpenAI Responses `computer_call` action dict into VoxPilot command lines."""
    if not isinstance(action, Mapping):
        return []
    plat = sys.platform if platform is None else platform
    kind = str(action.get("type") or "").strip().lower()

    if kind == "click":
        if "x" not in action or "y" not in action:
            return []
        x, y = _clamp_xy(action["x"], action["y"], width, height)
        btn = str(action.get("button") or "left").strip().lower()
        if btn == "back":
            return ["press alt+left" if plat == "win32" else "press cmd+["]
        if btn == "forward":
            return ["press alt+right" if plat == "win32" else "press cmd+]"]
        if btn == "wheel":
            btn = "middle"
        if btn not in {"left", "right", "middle"}:
            btn = "left"
        mods: list[str] = []
        raw_keys = action.get("keys")
        if isinstance(raw_keys, (list, tuple)):
            for rk in raw_keys:
                nk = normalize_openai_key(str(rk), platform=plat)
                if nk and _is_modifier_token(nk) and nk not in mods:
                    mods.append(nk)
        click_line = f"click {x} {y}" if btn == "left" else f"click {x} {y} {btn}"
        if not mods:
            return [click_line]
        return [*(f"hold {m}" for m in mods), click_line, *(f"release {m}" for m in reversed(mods))]

    if kind == "double_click":
        if "x" not in action or "y" not in action:
            return []
        x, y = _clamp_xy(action["x"], action["y"], width, height)
        return [f"double {x} {y}"]

    if kind == "triple_click":
        if "x" not in action or "y" not in action:
            return []
        x, y = _clamp_xy(action["x"], action["y"], width, height)
        return [f"click {x} {y} left x3"]

    if kind == "move":
        if "x" not in action or "y" not in action:
            return []
        x, y = _clamp_xy(action["x"], action["y"], width, height)
        return [f"move {x} {y}"]

    if kind == "drag":
        pts: list[tuple[int, int]] = []
        raw_path = action.get("path")
        if isinstance(raw_path, list):
            for pt in raw_path:
                if isinstance(pt, Mapping) and "x" in pt and "y" in pt:
                    pts.append(_clamp_xy(pt["x"], pt["y"], width, height))
                elif isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    pts.append(_clamp_xy(pt[0], pt[1], width, height))
        elif all(k in action for k in ("start_x", "start_y", "end_x", "end_y")):
            pts = [
                _clamp_xy(action["start_x"], action["start_y"], width, height),
                _clamp_xy(action["end_x"], action["end_y"], width, height),
            ]
        if len(pts) < 2:
            return []
        if len(pts) > _MAX_DRAG_WAYPOINTS:
            # Downsample evenly while preserving exact start and end coordinates.
            idxs = [round(i * (len(pts) - 1) / (_MAX_DRAG_WAYPOINTS - 1)) for i in range(_MAX_DRAG_WAYPOINTS)]
            pts = [pts[i] for i in idxs]
        coords = " ".join(f"{px} {py}" for px, py in pts)
        return [f"drag {coords}"]

    if kind == "scroll":
        x, y = _clamp_xy(action.get("x", width // 2), action.get("y", height // 2), width, height)
        sx = round(float(action.get("scroll_x", 0) or 0))
        sy = round(float(action.get("scroll_y", 0) or 0))
        if sx == 0 and sy == 0:
            return []
        # Small notch counts (1..10) scale to visible ~120px wheel notches; larger pixel deltas stay exact.
        if 1 <= abs(sx) <= 10:
            sx *= 120
        if 1 <= abs(sy) <= 10:
            sy *= 120
        sx = max(-3600, min(3600, sx))
        sy = max(-3600, min(3600, sy))
        return [f"scroll {x} {y} {sx} {sy}"]

    if kind == "type":
        text = str(action.get("text") or "")
        if not text:
            return []
        return [f"type {quote(text)}"]

    if kind == "keypress":
        raw_keys = action.get("keys")
        if isinstance(raw_keys, str):
            raw_list = [p for p in raw_keys.replace(" ", "").split("+") if p]
        elif isinstance(raw_keys, (list, tuple)):
            raw_list = [str(k) for k in raw_keys if str(k).strip() or k == " "]
        else:
            return []
        norm: list[str] = []
        for rk in raw_list:
            nk = normalize_openai_key(rk, platform=plat)
            if nk is not None:
                norm.append(nk)
        if not norm:
            return []
        has_mod = any(_is_modifier_token(k) for k in norm)
        if len(norm) == 1 or has_mod:
            return [f"press {'+'.join(norm)}"]
        return [f"press {k}" for k in norm]

    if kind == "wait":
        ms = round(float(action.get("ms", 800) or 800))
        ms = max(50, min(10_000, ms))
        return [f"wait {ms}"]

    if kind == "screenshot":
        return []

    return []


def is_screenshot_only_computer_call(item: Mapping[str, Any]) -> bool:
    """True when a Responses `computer_call` asks ONLY for a screenshot (no clicks/keys/waits)."""
    if not isinstance(item, Mapping) or item.get("type") != "computer_call":
        return False
    if item.get("pending_safety_checks"):
        return False
    actions = item.get("actions")
    if not isinstance(actions, list) or not actions:
        single = item.get("action")
        actions = [single] if isinstance(single, Mapping) else []
    if not actions:
        return False
    return all(
        isinstance(act, Mapping) and str(act.get("type") or "").strip().lower() == "screenshot"
        for act in actions
    )


def computer_call_item_to_lines(
    item: Mapping[str, Any],
    *,
    width: int,
    height: int,
    platform: str | None = None,
) -> list[str]:
    """Translate a Responses `computer_call` output item (batched GA or legacy single action)."""
    if not isinstance(item, Mapping):
        return []
    checks = item.get("pending_safety_checks") or []
    if isinstance(checks, list) and checks:
        msgs = []
        for c in checks:
            if isinstance(c, Mapping) and c.get("message"):
                msgs.append(str(c["message"]).strip())
            elif isinstance(c, str) and c.strip():
                msgs.append(c.strip())
        summary = "；".join(msgs)[:200] or "检测到敏感操作，请确认是否继续。"
        return [f"say {quote('需要你的安全确认：' + summary)}"]

    actions = item.get("actions")
    if not isinstance(actions, list) or not actions:
        single = item.get("action")
        actions = [single] if isinstance(single, Mapping) else []

    out: list[str] = []
    for act in actions:
        out.extend(computer_action_to_lines(act, width=width, height=height, platform=platform))
    if not out and actions:
        # Screenshot-only computer_call: advance cleanly to capture a fresh frame next turn.
        return ["wait 120"]
    return out


def function_call_item_to_lines(item: Mapping[str, Any]) -> list[str]:
    """Translate hybrid helper function calls (`open_app`, `close_app`) to VoxPilot lines."""
    if not isinstance(item, Mapping):
        return []
    name = str(item.get("name") or "").strip().lower()
    raw_args = item.get("arguments")
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
        except Exception:
            args = {}
    elif isinstance(raw_args, Mapping):
        args = dict(raw_args)
    else:
        args = {}

    if name == "open_app":
        target = str(args.get("name") or args.get("app") or "").strip()
        if not target:
            return []
        return [f"open {quote(target)}"]

    if name == "close_app":
        target = str(args.get("target") or args.get("name") or "window").strip() or "window"
        quit_tray = bool(args.get("quit_tray") or args.get("force"))
        verb = "quit" if quit_tray else "close"
        return [f"{verb} {quote(target)}"]

    return []


def extract_message_text(item: Mapping[str, Any]) -> str:
    """Extract plain text from a Responses `message` output item."""
    if not isinstance(item, Mapping):
        return ""
    content = item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for part in content:
        if isinstance(part, Mapping):
            t = part.get("text")
            if isinstance(t, str) and t:
                parts.append(t)
    return "".join(parts)


def finalize_text_as_commands(text: str, *, width: int, height: int) -> list[str]:
    """Convert a tool-free final text reply from a native computer-use turn into `done "..."`."""
    raw = (text or "").strip()
    if not raw:
        return []
    valid_cmds: list[str] = []
    for ln in raw.splitlines():
        p = parse_line(ln, width=width, height=height)
        if isinstance(p, Command):
            valid_cmds.append(p.raw)
    if valid_cmds:
        return valid_cmds
    cleaned = " ".join(raw.split()).strip().strip("`")
    if not cleaned:
        return []
    return [f"done {quote(cleaned[:240])}"]


def should_fallback_from_computer_tool(status_code: int, detail: str) -> bool:
    """True when an HTTP error indicates the endpoint/org/model rejects `tools: [{type: 'computer'}]`."""
    if status_code not in (400, 404, 422):
        return False
    low = (detail or "").lower()
    if not low:
        return True
    return any(
        tok in low
        for tok in ("computer", "tool", "truncation", "unsupported", "not allowed", "not supported", "invalid_value", "unknown")
    )


def create(model, config):
    """Provider factory for explicit `openai-computer-use:<model>` specs."""
    from .openai_responses import OpenAIResponses

    p = OpenAIResponses(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
        reasoning_effort=getattr(config, "reasoning_effort", "") or "low",
        computer_use=True,
    )
    p.name = f"openai-computer-use:{model}"
    return p

"""Key names -> macOS virtual key codes (ANSI layout) and modifier flags.

Pure data, no pyobjc import, so the parser and tests can use it anywhere.
"""
from __future__ import annotations

import sys

KEY_CODES: dict[str, int] = {
    # letters
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32,
    "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    # digits
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
    # punctuation
    "=": 24, "+": 24, "-": 27, "]": 30, "[": 33, "'": 39, ";": 41, "\\": 42, ",": 43, "/": 44,
    ".": 47, "`": 50,
    # named keys
    "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53,
    "forwarddelete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "help": 114, "capslock": 57,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "volumeup": 72, "volumedown": 73, "mute": 74,
    # modifiers
    "cmd": 55, "shift": 56, "option": 58, "control": 59, "fn": 63,
    "rightcmd": 54, "rightshift": 60, "rightoption": 61, "rightcontrol": 62,
}

ALIASES: dict[str, str] = {
    "command": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd", "windows": "cmd", "lwin": "cmd", "⌘": "cmd",
    "rightwin": "rightcmd", "rwin": "rightcmd",
    "rightalt": "rightoption", "ralt": "rightoption",
    "rightctrl": "rightcontrol", "rctrl": "rightcontrol",
    "lshift": "shift", "rshift": "rightshift",
    "lctrl": "control", "lalt": "option",
    "alt": "option", "opt": "option", "⌥": "option",
    "ctrl": "control", "ctl": "control", "⌃": "control",
    "⇧": "shift",
    "enter": "return", "ret": "return", "↩": "return",
    "esc": "escape",
    "backspace": "delete", "bksp": "delete", "del": "forwarddelete",
    "pgup": "pageup", "pgdn": "pagedown", "page_up": "pageup", "page_down": "pagedown",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "spacebar": "space", "minus": "-", "equal": "=", "equals": "=", "comma": ",",
    "period": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'",
    "backtick": "`", "grave": "`", "plus": "+",
}

MODIFIER_FLAGS: dict[str, int] = {
    "shift": 0x00020000,
    "control": 0x00040000,
    "option": 0x00080000,
    "cmd": 0x00100000,
    "fn": 0x00800000,
    "rightshift": 0x00020000,
    "rightcontrol": 0x00040000,
    "rightoption": 0x00080000,
    "rightcmd": 0x00100000,
}

MODIFIERS = frozenset(MODIFIER_FLAGS)

# Canonical key names -> Windows Virtual-Key (VK_*) codes.
WIN_VK_CODES: dict[str, int] = {
    **{ch: ord(ch.upper()) for ch in "abcdefghijklmnopqrstuvwxyz"},
    **{ch: ord(ch) for ch in "0123456789"},
    # OEM punctuation (US ANSI layout)
    "=": 0xBB, "+": 0xBB, "-": 0xBD, "[": 0xDB, "]": 0xDD, "'": 0xDE, ";": 0xBA,
    "\\": 0xDC, ",": 0xBC, "/": 0xBF, ".": 0xBE, "`": 0xC0,
    # Named keys (note: canonical "delete" = Backspace 0x08; "forwarddelete" = VK_DELETE 0x2E)
    "return": 0x0D, "tab": 0x09, "space": 0x20, "delete": 0x08, "escape": 0x1B,
    "forwarddelete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "help": 0x2F, "capslock": 0x14,
    "insert": 0x2D, "printscreen": 0x2C, "scrolllock": 0x91, "numlock": 0x90, "pause": 0x13, "apps": 0x5D,
    # Function keys
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    # Media keys
    "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD,
    # Modifiers (Meta/Super is canonical "cmd" -> VK_LWIN; Alt is "option" -> VK_LMENU)
    "cmd": 0x5B, "shift": 0xA0, "option": 0xA4, "control": 0xA2,
    "rightcmd": 0x5C, "rightshift": 0xA1, "rightoption": 0xA5, "rightcontrol": 0xA3,
}

# Windows VK_* codes that require KEYEVENTF_EXTENDEDKEY in SendInput.
WIN_EXTENDED_VKS: frozenset[int] = frozenset(
    {
        0x2D,  # VK_INSERT
        0x2E,  # VK_DELETE
        0x24,  # VK_HOME
        0x23,  # VK_END
        0x21,  # VK_PRIOR (PageUp)
        0x22,  # VK_NEXT (PageDown)
        0x25,  # VK_LEFT
        0x26,  # VK_UP
        0x27,  # VK_RIGHT
        0x28,  # VK_DOWN
        0x90,  # VK_NUMLOCK
        0x2C,  # VK_SNAPSHOT (PrintScreen)
        0x91,  # VK_SCROLL
        0x5B,  # VK_LWIN
        0x5C,  # VK_RWIN
        0x5D,  # VK_APPS
        0xA3,  # VK_RCONTROL
        0xA5,  # VK_RMENU
        0xAD,  # VK_VOLUME_MUTE
        0xAE,  # VK_VOLUME_DOWN
        0xAF,  # VK_VOLUME_UP
    }
)


def win_vk_for(key: str) -> int | None:
    """Resolve a canonical or aliased key name to a Windows VK_* code, or None."""
    if key in WIN_VK_CODES:
        return WIN_VK_CODES[key]
    canonical = normalize_key(key)
    if canonical is not None:
        return WIN_VK_CODES.get(canonical)
    return WIN_VK_CODES.get(key.strip().lower())


def is_win_extended(vk: int) -> bool:
    """True when `vk` requires KEYEVENTF_EXTENDEDKEY for SendInput."""
    return vk in WIN_EXTENDED_VKS


def normalize_key(name: str) -> str | None:
    """Return the canonical key name, or None if unknown."""
    k = name.strip().lower()
    if not k:
        return None
    if len(k) == 1 and k in KEY_CODES:
        return k
    # Keep the internal Quartz names stable across platforms. On Windows
    # the literal Delete key is forward delete, while Backspace remains 0x08.
    if sys.platform == "win32" and k == "delete":
        return "forwarddelete"
    k = ALIASES.get(k, k)
    return k if k in KEY_CODES else None


def parse_combo(combo: str) -> list[str] | None:
    """"cmd+shift+t" -> ["cmd", "shift", "t"]; None if any key is unknown."""
    text = combo.strip()
    if text == "+":
        return None
    parts = [p for p in text.replace(" ", "").split("+")]
    # "cmd++" means cmd and "+"; treat empty trailing part as "+"
    if parts and parts[-1] == "" and text.endswith("++"):
        parts = parts[:-2] + ["+"]
    keys: list[str] = []
    for p in parts:
        if not p:
            return None
        n = normalize_key(p)
        if n is None:
            return None
        keys.append(n)
    return keys or None


def flags_for(keys: list[str] | set[str]) -> int:
    f = 0
    for k in keys:
        f |= MODIFIER_FLAGS.get(k, 0)
    return f

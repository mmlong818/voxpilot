"""Line-command grammar, incremental parser and validation.

One command per line; a line is executed as soon as its newline arrives.

    move X Y            click X Y [left|right|middle] [xN]     double X Y
    drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
    press KEY[+KEY]     hold KEY | release KEY                  wait MS
    hold mouse [left|right|middle] | release mouse
    inspect X Y W H     say "short spoken reply"                done "summary"
    task add "..." | task activate ID | task done ID | note "..."
    point "Click the Apply button"   (hand one mouse step to the pointer lane)
    open "Safari" | open "Downloads"  (open or bring forward an app, or open a
                                       folder; the client resolves the name)
    press #N | click #N  type #N "text"  focus #N   (act on element N of the
                                                     accessibility table)
    point X Y ["label"] | point #N ["label"]        (Guide: show, never act)
    circle X Y R    arrow X1 Y1 X2 Y2    highlight X Y W H    clear
                                                    (ink on the overlay; an
                                                     `ink ` prefix is accepted)

Coordinates are screenshot pixels. Element lines are valid only when the
parser has the element table the model was shown (`elements=`); the id must
be in it. They carry no coordinates: the client acts on the element itself. The parser is lenient with what models
actually write: bullets, numbering, backticks, code fences, commas between
numbers, `click(10, 20)` and smart quotes are accepted. Prose lines that do
not start with a verb are ignored (kept in `LineParser.prose`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Union

from .act.keys import MODIFIERS, normalize_key, parse_combo

INK_VERBS = {"circle", "arrow", "highlight", "polyline", "label", "backdrop", "clear"}
VERBS = {
    "move", "click", "double", "drag", "scroll", "type", "press", "hold", "release",
    "wait", "inspect", "say", "done", "task", "note", "point", "focus", "open", "close", "ink",
} | INK_VERBS
VERB_ALIASES = {
    "doubleclick": "double", "double_click": "double", "dblclick": "double",
    "rightclick": "click", "right_click": "click", "mouse_move": "move", "hover": "move",
    "key": "press", "hotkey": "press", "keypress": "press", "sleep": "wait",
    "finish": "done", "write": "type", "quit": "close",
    "bg": "backdrop", "stroke": "polyline",
}
# Commands that change the outside world (used by safety and timing).
# Element commands (internal verbs; the wire line is `press #N`, `type #N "..."`,
# `focus #N`). They act on an accessibility element by its id in the table.
ELEMENT_VERBS = {"el_press", "el_type", "el_focus"}
MUTATING = {"click", "double", "drag", "type", "press", "hold", "scroll", "open", "close"} | ELEMENT_VERBS
POINTER = {"move", "click", "double", "drag", "scroll", "inspect"}
# Guide mode shows, it never acts: `point X Y` (point_at), `point #N`
# (el_point) and ink only draw on the client's overlay.
SHOW_VERBS = {"point_at", "el_point"} | INK_VERBS
# Element-id lines the client resolves in its table (acting or not).
ELEMENT_REF_VERBS = ELEMENT_VERBS | {"el_point"}
# Lines with screenshot coordinates (grid conversion, stale checks).
COORD_VERBS = POINTER | {"point_at", "circle", "arrow", "highlight", "polyline", "label"}
# Everything Guide mode lets through. Anything else (including `open` / `close`) is
# refused in code (brain and client), so a verb added later is refused until
# it is listed here.
GUIDE_VERBS = {"say", "done", "note", "task", "wait", "inspect"} | SHOW_VERBS
STRING_VERBS = {"type", "say", "done", "note", "point", "open", "close"}
MAX_WAIT_MS = 10_000
MAX_TYPE_CHARS = 2_000
MAX_POINT_CHARS = 200
MAX_OPEN_CHARS = 200
MAX_LABEL_CHARS = 120
MAX_ELEMENT_ID = 100_000
_ELEMENT = re.compile(r"#(\d{1,6})\b(.*)$", re.S)


def quote(text: str) -> str:
    """Double-quoted, with the escapes `_unquote` (and the Swift parser) read."""
    s = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


def element_name(el: dict) -> str:
    """The element's visible name: title, label, placeholder, then id."""
    for k in ("title", "label", "placeholder", "id"):
        v = el.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def element_role(el: dict) -> str:
    """AXButton -> button, AXTextField -> textfield."""
    r = str(el.get("role") or "")
    return (r[2:] if r.startswith("AX") else r).lower() or "element"


def element_text(cmd: "Command") -> str:
    """What an element id stands for: `button "Send"` (name capped at 80
    characters), or "" for other commands. Role and name come from the
    target app, so callers treat this as untrusted app text."""
    el = cmd.args.get("element") if cmd.verb in ELEMENT_REF_VERBS else None
    if not el:
        return ""
    name = element_name(el)
    return f"{element_role(el)}{' ' + quote(name[:80]) if name else ''}"


def describe_command(cmd: "Command") -> str:
    """The line plus what an element id stands for, for the confirmation pill
    and logs: `press #12 (button "Send")`."""
    what = element_text(cmd)
    return f"{cmd.raw} ({what})" if what else cmd.raw


@dataclass
class Command:
    verb: str
    args: dict[str, Any]
    raw: str
    index: int = 0
    # The line as the model wrote it, when `raw` was rewritten (coordinates
    # converted from the model's grid). Shown back to that model.
    source: str | None = None

    def summary(self) -> str:
        return self.raw

    @property
    def as_written(self) -> str:
        return self.source or self.raw


@dataclass
class Rejected:
    raw: str
    reason: str
    index: int = 0


Parsed = Union[Command, Rejected]

_PREFIX = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?")
_NUM = r"-?\d+(?:\.\d+)?"
_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})


def _unquote(text: str) -> str:
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1]
        out, i = [], 0
        while i < len(s):
            ch = s[i]
            if ch == "\\" and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({"n": "\n", "t": "\t", '"': '"', "'": "'", "\\": "\\"}.get(nxt, "\\" + nxt))
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return s


def _unterminated_quote(text: str) -> bool:
    """True when `text` opens a quote that never closes (a cut-off line)."""
    s = text.strip()
    if not s or s[0] not in "\"'":
        return False
    i = 1
    while i < len(s):
        if s[i] == "\\":
            i += 2
            continue
        if s[i] == s[0]:
            return False
        i += 1
    return True


def _clean(line: str) -> str:
    s = line.translate(_SMART).strip()
    s = _PREFIX.sub("", s, count=1)
    s = s.rstrip("`").strip()
    # click(10, 20) / click 10,20 -> click 10 20
    s = re.sub(r"^([A-Za-z_]+)\((.*)\)\s*;?$", r"\1 \2", s)
    return s


def _nums(tokens: list[str], n: int) -> list[int] | None:
    if len(tokens) < n:
        return None
    out = []
    for t in tokens[:n]:
        if not re.fullmatch(_NUM, t):
            return None
        value = float(t)
        if not -(2**31) <= value <= 2**31 - 1:
            return None
        out.append(round(value))
    return out


def _label(tail: str) -> str | None:
    """An optional quoted label after a point: "" when absent, None when the
    tail is not one short quoted string."""
    tail = tail.strip()
    if tail.startswith(":"):
        tail = tail[1:].strip()
    if not tail:
        return ""
    if not (len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]):
        return None
    text = " ".join(_unquote(tail).split())
    if len(text) > MAX_LABEL_CHARS or not text.isprintable():
        return None
    return text


def _element_line(verb: str, verb_raw: str, verb_word: str, rest: str, raw: str, index: int, elements) -> Parsed | None:
    """`press #N`, `click #N`, `type #N "text"`, `focus #N`, `point #N "label"`."""

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    m = _ELEMENT.match(rest)
    if not m:
        return None if verb_word[0].isupper() else bad(f"{verb} needs #N (an element id from the table)")
    n, tail = int(m.group(1)), m.group(2).strip()
    if not 1 <= n <= MAX_ELEMENT_ID:
        return bad(f"no element #{n} in the table")
    text = None
    label = None
    if verb == "point":
        label = _label(tail)
        if label is None:
            return bad('point #N takes an optional quoted label: point #N "label"')
        kind = "el_point"
    elif verb in {"press", "click"}:
        if verb_raw in {"rightclick", "right_click"} or tail:
            return bad("press #N takes no options; use coordinates for right or multiple clicks")
        kind = "el_press"
    elif verb == "focus":
        if tail:
            return bad("focus #N takes no options")
        kind = "el_focus"
    else:
        if tail.startswith(":"):
            tail = tail[1:].strip()
        if not (len(tail) >= 2 and tail[0] in "\"'" and tail[-1] == tail[0]):
            return bad('type #N needs quoted text: type #N "text"')
        text = _unquote(tail)
        if not text:
            return bad("type needs text")
        if len(text) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        kind = "el_type"
    if elements is None:
        return bad("no element table this turn; use coordinates")
    el = elements.get(n)
    if not isinstance(el, dict):
        return bad(f"no element #{n} in the table")
    if kind not in {"el_focus", "el_point"} and el.get("enabled") is False:
        return bad(f"element #{n} is disabled")
    args: dict[str, Any] = {"el": n, "element": el, "table": getattr(elements, "table", None)}
    if kind == "el_point":
        args["label"] = label or element_name(el)[:MAX_LABEL_CHARS]
        line = f"point #{n}" + (f" {quote(label)}" if label else "")
    elif text is None:
        line = f"{'focus' if kind == 'el_focus' else 'press'} #{n}"
    else:
        args["text"] = text
        line = f"type #{n} {quote(text)}"
    return Command(kind, args, line, index, source=raw if raw != line else None)


_INK_COLOR_MAP: dict[str, str] = {
    "amber": "#d97706",
    "orange": "#ea580c",
    "red": "#dc2626",
    "blue": "#2563eb",
    "green": "#16a34a",
    "purple": "#7c3aed",
    "yellow": "#eab308",
    "white": "#ffffff",
    "black": "#0f172a",
    "dark": "rgba(15, 23, 42, 0.34)",
    "dim": "rgba(15, 23, 42, 0.30)",
}
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_MAX_POLYLINE_POINTS = 32


def _parse_ink_color(token: str) -> str | None:
    t = token.strip()
    if not t:
        return None
    if t.lower() in _INK_COLOR_MAP:
        return _INK_COLOR_MAP[t.lower()]
    if _HEX_COLOR_RE.fullmatch(t):
        return t
    return None


def _ink_line(verb: str, verb_word: str, rest: str, raw: str, index: int, in_bounds) -> Parsed | None:
    """`circle X Y R`, `arrow X1 Y1 X2 Y2`, `highlight X Y W H`, `polyline ...`, `label ...`, `bg on/off`, `clear`."""

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    if verb == "clear":
        return Command("clear", {}, raw, index) if not rest else None

    if verb == "backdrop":
        btoks = [t for t in re.split(r"[\s,]+", rest) if t]
        if not btoks or btoks[0].lower() not in {"on", "off"}:
            return None if verb_word[0].isupper() else bad("bg/backdrop needs on [COLOR] or off")
        is_on = btoks[0].lower() == "on"
        args: dict[str, Any] = {"on": is_on}
        if len(btoks) >= 2:
            col = _parse_ink_color(btoks[1])
            if col is None:
                return bad(f"unknown backdrop color {btoks[1]!r}")
            args["color"] = col
        return Command("backdrop", args, raw, index)

    if verb == "label":
        lm = re.match(rf"({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        if not lm:
            return None if verb_word[0].isupper() else bad('label needs X Y [COLOR] "text"')
        xy = _nums([lm.group(1), lm.group(2)], 2)
        if xy is None:
            return bad('label needs X Y [COLOR] "text"')
        if not in_bounds(*xy):
            return bad(f"label point {xy[0]},{xy[1]} outside screenshot")
        tail = lm.group(3).strip()
        color = None
        if tail and tail[0] not in "\"':":
            first, _, after = tail.partition(" ")
            maybe_col = _parse_ink_color(first)
            if maybe_col is not None:
                color = maybe_col
                tail = after.strip()
        text = _label(tail)
        if not text:
            return bad('label needs quoted text: label X Y [COLOR] "text"')
        args = {"x": xy[0], "y": xy[1], "text": text}
        if color:
            args["color"] = color
        return Command("label", args, raw, index)

    tokens = [t for t in re.split(r"[\s,]+", rest) if t]
    if not tokens or not re.match(_NUM, tokens[0]):
        return None

    if verb == "polyline":
        color = None
        if tokens and not re.fullmatch(_NUM, tokens[-1]):
            color = _parse_ink_color(tokens[-1])
            if color is None:
                return bad(f"unknown polyline color {tokens[-1]!r}")
            tokens = tokens[:-1]
        if len(tokens) < 4 or len(tokens) % 2 != 0 or len(tokens) > _MAX_POLYLINE_POINTS * 2:
            return bad("polyline needs 2-32 X Y coordinate pairs")
        v = _nums(tokens, len(tokens))
        if v is None:
            return bad("polyline needs numeric X Y coordinate pairs")
        pts = [(v[i], v[i + 1]) for i in range(0, len(v), 2)]
        if not all(in_bounds(px, py) for px, py in pts):
            return bad("polyline point outside screenshot")
        args = {"points": pts}
        if color:
            args["color"] = color
        return Command("polyline", args, raw, index)

    n = {"circle": 3, "arrow": 4, "highlight": 4}[verb]
    v = _nums(tokens, n)
    if v is None or len(tokens) != n:
        return bad({"circle": "circle needs X Y R", "arrow": "arrow needs X1 Y1 X2 Y2",
                    "highlight": "highlight needs X Y W H"}[verb])
    if verb == "circle":
        if not in_bounds(v[0], v[1]):
            return bad(f"circle centre {v[0]},{v[1]} outside screenshot")
        if v[2] <= 0:
            return bad("circle needs a positive R")
        return Command("circle", {"x": v[0], "y": v[1], "r": v[2]}, raw, index)
    if verb == "arrow":
        if not (in_bounds(v[0], v[1]) and in_bounds(v[2], v[3])):
            return bad("arrow point outside screenshot")
        if (v[0], v[1]) == (v[2], v[3]):
            return bad("arrow needs two different points")
        return Command("arrow", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)
    if not in_bounds(v[0], v[1]):
        return bad(f"highlight corner {v[0]},{v[1]} outside screenshot")
    if v[2] <= 0 or v[3] <= 0:
        return bad("highlight needs positive W H")
    return Command("highlight", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)


_SIGNED_NUM = r"[+-]\d+(?:\.\d+)?"
_MAX_DRAG_WAYPOINTS = 8


def _parse_relative_xy(
    tokens: list[str],
    width: int | None,
    height: int | None,
) -> tuple[int, int, bool, bool] | None:
    """Parse explicit signed relative offsets like `+15 -8` or mixed-axis `+0 320` / `500 +20`.

    Safety rule: an unsigned axis combined with a negative-only other axis (e.g. `-5 10`)
    returns None so out-of-bounds negative absolute coordinates remain strictly rejected.
    """
    if len(tokens) < 2:
        return None
    t0, t1 = tokens[0], tokens[1]
    if not (re.fullmatch(r"[+-]?\d+(?:\.\d+)?", t0) and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", t1)):
        return None
    s0 = bool(re.fullmatch(_SIGNED_NUM, t0))
    s1 = bool(re.fullmatch(_SIGNED_NUM, t1))
    if not (s0 or s1):
        return None
    # Require either BOTH signed (+/-) OR at least one explicit `+` sign (so `click -5 10` stays Rejected).
    if not (s0 and s1) and not (t0.startswith("+") or t1.startswith("+")):
        return None
    vx = round(float(t0))
    vy = round(float(t1))
    lim_x = max(width or 4096, 4096)
    lim_y = max(height or 4096, 4096)
    if s0 and abs(vx) > lim_x:
        return None
    if s1 and abs(vy) > lim_y:
        return None
    if not s0:
        if width is not None and not (0 <= vx < width):
            return None
        if vx < 0:
            return None
    if not s1:
        if height is not None and not (0 <= vy < height):
            return None
        if vy < 0:
            return None
    return vx, vy, s0, s1


def parse_line(line: str, *, width: int | None = None, height: int | None = None, index: int = 0,
               elements=None) -> Parsed | None:
    """Parse one line. Returns None for blank lines and prose.

    `elements`: the element table the model was shown this turn (anything
    with `.get(n) -> dict`, optionally `.table` for its id). Without it,
    element lines are rejected so the model falls back to coordinates.
    """
    s = _clean(line)
    if not s or s.startswith("#") or s.startswith("//"):
        return None
    m = re.match(r"([A-Za-z_]+)\b(.*)$", s)
    if not m:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()
    verb_raw = verb
    verb = VERB_ALIASES.get(verb, verb)
    if verb not in VERBS:
        return None
    # A capitalised prose sentence like "Move the mouse to..." has no numbers;
    # treat verb lines that clearly aren't commands as prose, not errors.
    raw = s

    def bad(reason: str) -> Rejected:
        return Rejected(raw=raw, reason=reason, index=index)

    def in_bounds(x: int, y: int) -> bool:
        if width is None or height is None:
            return x >= 0 and y >= 0
        return 0 <= x < width and 0 <= y < height

    if verb == "ink":
        sub = re.match(r"([A-Za-z_]+)\b(.*)$", rest)
        if not sub or sub.group(1).lower() not in INK_VERBS:
            return None if m.group(1)[0].isupper() else bad("ink needs circle, arrow, highlight or clear")
        verb, rest = sub.group(1).lower(), sub.group(2).strip()

    if verb == "focus" or (verb in {"press", "click", "type", "point"} and rest.startswith("#")):
        return _element_line(verb, verb_raw, m.group(1), rest, raw, index, elements)

    if verb == "point" and re.match(_NUM, rest):
        # Guide mode: show a place (the pointer overlay flies there with a label).
        pm = re.match(rf"({_NUM})[\s,]+({_NUM})(.*)$", rest, re.S)
        xy = _nums([pm.group(1), pm.group(2)], 2) if pm else None
        if xy is None:
            return bad('point needs X Y: point X Y "label"')
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        label = _label(pm.group(3))
        if label is None:
            return bad('point X Y takes an optional quoted label: point X Y "label"')
        return Command("point_at", {"x": xy[0], "y": xy[1], "label": label}, raw, index)

    if verb in INK_VERBS:
        return _ink_line(verb, m.group(1), rest, raw, index, in_bounds)

    if verb in STRING_VERBS:
        quoted = len(rest) >= 2 and rest[0] in "\"'" and rest[-1] == rest[0]
        if not quoted and m.group(1)[0].isupper():
            return None  # "Type the query into..." is prose, not a command
        if rest.startswith(":"):
            rest = rest[1:].strip()
        if verb == "close":
            force = verb_raw == "quit"
            if not rest:
                return Command("close", {"text": "current" if force else "window", "force": force}, raw, index)
            if re.search(r"\s+force$", rest, re.I):
                force = True
                rest = re.sub(r"\s+force$", "", rest, flags=re.I).strip()
            if _unterminated_quote(rest):
                return bad("unterminated quoted string")
            text = _unquote(rest) or ("current" if force else "window")
            if len(text) > MAX_OPEN_CHARS or not text.isprintable():
                return bad(f"close needs a short app/window target (1-{MAX_OPEN_CHARS} printable chars)")
            return Command("close", {"text": text, "force": force}, raw, index)
        if _unterminated_quote(rest):
            return bad("unterminated quoted string")
        text = _unquote(rest)
        if verb in {"type"} and not text:
            return bad("type needs text")
        if verb == "type" and len(text) > MAX_TYPE_CHARS:
            return bad(f"type text longer than {MAX_TYPE_CHARS} chars")
        if verb == "point" and not (text.strip() and len(text) <= MAX_POINT_CHARS and text.isprintable()):
            return bad(f"point needs one short instruction (1-{MAX_POINT_CHARS} printable chars)")
        if verb == "open" and not (text.strip() and len(text) <= MAX_OPEN_CHARS and text.isprintable()):
            return bad(f"open needs an app or folder name (1-{MAX_OPEN_CHARS} printable chars)")
        return Command(verb, {"text": text}, raw, index)

    tokens = [t for t in re.split(r"[\s,]+", rest) if t]

    if verb in {"move", "double"}:
        rel_xy = _parse_relative_xy(tokens, width, height)
        if rel_xy is not None:
            vx, vy, rx, ry = rel_xy
            rargs: dict[str, Any] = {"x": vx, "y": vy, "rel": True}
            if rx != ry:
                rargs["rel_x"] = rx
                rargs["rel_y"] = ry
            return Command(verb, rargs, raw, index)
        xy = _nums(tokens, 2)
        if xy is None:
            return bad(f"{verb} needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
        if not in_bounds(*xy):
            return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        return Command(verb, {"x": xy[0], "y": xy[1]}, raw, index)

    if verb == "click":
        rel_xy = _parse_relative_xy(tokens, width, height)
        if rel_xy is not None:
            vx, vy, rx, ry = rel_xy
            xy = [vx, vy]
            is_rel = True
        else:
            is_rel = False
            rx = ry = False
            xy = _nums(tokens, 2)
            if xy is None:
                return bad("click needs X Y") if tokens and re.match(_NUM, tokens[0]) else None
            if not in_bounds(*xy):
                return bad(f"point {xy[0]},{xy[1]} outside screenshot")
        button = "right" if verb_raw in {"rightclick", "right_click"} else "left"
        count = 1
        for t in tokens[2:]:
            tl = t.lower()
            if tl in {"left", "right", "middle"}:
                button = tl
            elif re.fullmatch(r"x[1-3]", tl):
                count = int(tl[1:])
            else:
                return bad(f"unknown click option {t!r}")
        if not 1 <= count <= 3:
            return bad("click count must be 1-3")
        args: dict[str, Any] = {"x": xy[0], "y": xy[1], "button": button, "count": count}
        if is_rel:
            args["rel"] = True
            if rx != ry:
                args["rel_x"] = rx
                args["rel_y"] = ry
        return Command("click", args, raw, index)

    if verb == "drag":
        if len(tokens) >= 6 and len(tokens) % 2 == 0 and len(tokens) <= _MAX_DRAG_WAYPOINTS * 2:
            v = _nums(tokens, len(tokens))
            if v is not None:
                pts = [(v[i], v[i + 1]) for i in range(0, len(v), 2)]
                if not all(in_bounds(px, py) for px, py in pts):
                    return bad("drag point outside screenshot")
                return Command(
                    "drag",
                    {"x1": pts[0][0], "y1": pts[0][1], "x2": pts[-1][0], "y2": pts[-1][1], "waypoints": pts},
                    raw,
                    index,
                )
        v = _nums(tokens, 4)
        if v is None:
            return bad("drag needs X1 Y1 X2 Y2")
        if not (in_bounds(v[0], v[1]) and in_bounds(v[2], v[3])):
            return bad("drag point outside screenshot")
        return Command("drag", {"x1": v[0], "y1": v[1], "x2": v[2], "y2": v[3]}, raw, index)

    if verb == "scroll":
        cx = (width // 2) if width else 640
        cy = (height // 2) if height else 360
        if tokens and tokens[0].lower() in {"up", "down", "left", "right"}:
            direction = tokens[0].lower()
            amount = 360
            if len(tokens) >= 2 and re.fullmatch(_NUM, tokens[1]):
                raw_n = abs(round(float(tokens[1])))
                if raw_n > 0:
                    # Treat small counts (1..30) as scroll notches (~120px each); larger values as pixels.
                    amount = min(3600, raw_n * 120 if raw_n <= 30 else raw_n)
            dx = amount if direction == "right" else (-amount if direction == "left" else 0)
            dy = amount if direction == "down" else (-amount if direction == "up" else 0)
            return Command("scroll", {"x": cx, "y": cy, "dx": dx, "dy": dy}, f"scroll {cx} {cy} {dx} {dy}", index, source=raw)
        v = _nums(tokens, 4)
        if v is None:
            if len(tokens) == 2:
                v2 = _nums(tokens, 2)
                if v2 is not None:
                    return Command("scroll", {"x": cx, "y": cy, "dx": v2[0], "dy": v2[1]}, f"scroll {cx} {cy} {v2[0]} {v2[1]}", index, source=raw)
            return bad("scroll needs X Y DX DY (or scroll down/up [N])")
        if not in_bounds(v[0], v[1]):
            return bad("scroll point outside screenshot")
        return Command("scroll", {"x": v[0], "y": v[1], "dx": v[2], "dy": v[3]}, raw, index)

    if verb == "inspect":
        v = _nums(tokens, 4)
        if v is None:
            return bad("inspect needs X Y W H")
        if v[2] <= 0 or v[3] <= 0:
            return bad("inspect needs positive W H")
        return Command("inspect", {"x": v[0], "y": v[1], "w": v[2], "h": v[3]}, raw, index)

    if verb == "press":
        if not tokens:
            return bad("press needs KEY[+KEY]")
        combo = parse_combo(rest.replace(" ", "")) if "+" in rest else parse_combo(tokens[0])
        if combo is None:
            return bad(f"unknown key in {rest!r}")
        return Command("press", {"keys": combo}, raw, index)

    if verb in {"hold", "release"}:
        if not tokens:
            return bad(f"{verb} needs KEY")
        if tokens[0].lower() == "mouse":
            # hold mouse [left|right|middle] / release mouse: press or release a
            # button at the current pointer (pair with move for drags).
            button = tokens[1].lower() if len(tokens) > 1 else "left"
            if button not in {"left", "right", "middle"}:
                return bad(f"unknown mouse button {tokens[1]!r}")
            return Command(verb, {"key": "mouse", "button": button, "modifier": False}, raw, index)
        key = normalize_key(tokens[0])
        if key is None:
            if verb == "release" and tokens[0].lower() == "all":
                return Command("release", {"key": "all"}, raw, index)
            return bad(f"unknown key {tokens[0]!r}")
        return Command(verb, {"key": key, "modifier": key in MODIFIERS}, raw, index)

    if verb == "wait":
        v = _nums(tokens, 1)
        if v is None:
            return bad("wait needs MS")
        if not 0 <= v[0] <= MAX_WAIT_MS:
            return bad(f"wait must be 0-{MAX_WAIT_MS} ms")
        return Command("wait", {"ms": v[0]}, raw, index)

    if verb == "task":
        sub, _, tail = rest.partition(" ")
        sub = sub.lower()
        if sub == "add":
            if _unterminated_quote(tail):
                return bad("unterminated quoted string")
            text = _unquote(tail)
            if not text:
                return bad("task add needs text")
            return Command("task", {"op": "add", "text": text}, raw, index)
        if sub in {"activate", "done"}:
            tid = tail.strip().strip('"')
            if not re.fullmatch(r"[0-9]{1,18}", tid):
                return bad(f"task {sub} needs a numeric ID")
            return Command("task", {"op": sub, "id": int(tid)}, raw, index)
        return bad("task needs add|activate|done")

    return None


# --------------------------------------------------------------- coordinates
# How a model writes X and Y. "pixels": screenshot pixels (the grammar's
# native space). "norm1000": a 0-1000 grid over the screenshot, x then y,
# which Gemini models use whatever the prompt says. Lines in "norm1000" are
# validated on the grid, then converted to the frame's pixels (the whole
# display or the app crop, whichever the frame is) and rewritten, so the
# safety gate, the logs and the client only ever see pixels.
PIXELS, NORM1000 = "pixels", "norm1000"
COORDINATE_SPACES = (PIXELS, NORM1000)
GRID = 1000


def grid_to_px(value: int, size: int) -> int:
    """0-1000 grid -> [0, size - 1] pixels (same rule as Gemini computer use)."""
    v = max(0, min(GRID - 1, value))
    return max(0, min(size - 1, int(v / GRID * size)))


def grid_len_to_px(value: int, size: int) -> int:
    """A width or height on the grid -> pixels, at least 1."""
    return max(1, round(max(0, min(GRID, value)) / GRID * size))


def format_command(cmd: Command) -> str:
    """Canonical line for a pointer command (used after a coordinate change)."""
    a = cmd.args
    if cmd.verb in {"move", "double"}:
        if a.get("rel"):
            rx = bool(a.get("rel_x", True))
            ry = bool(a.get("rel_y", True))
            sx = f"{a['x']:+d}" if rx else f"{a['x']}"
            sy = f"{a['y']:+d}" if ry else f"{a['y']}"
            return f"{cmd.verb} {sx} {sy}"
        return f"{cmd.verb} {a['x']} {a['y']}"
    if cmd.verb == "click":
        tail = f" {a['button']}" + (f" x{a['count']}" if a["count"] > 1 else "")
        if a.get("rel"):
            rx = bool(a.get("rel_x", True))
            ry = bool(a.get("rel_y", True))
            sx = f"{a['x']:+d}" if rx else f"{a['x']}"
            sy = f"{a['y']:+d}" if ry else f"{a['y']}"
            return f"click {sx} {sy}{tail}"
        return f"click {a['x']} {a['y']}{tail}"
    if cmd.verb == "drag":
        if a.get("waypoints"):
            coords = " ".join(f"{px} {py}" for px, py in a["waypoints"])
            return f"drag {coords}"
        return f"drag {a['x1']} {a['y1']} {a['x2']} {a['y2']}"
    if cmd.verb == "scroll":
        return f"scroll {a['x']} {a['y']} {a['dx']} {a['dy']}"
    if cmd.verb in {"inspect", "highlight"}:
        return f"{cmd.verb} {a['x']} {a['y']} {a['w']} {a['h']}"
    if cmd.verb == "point_at":
        return f"point {a['x']} {a['y']}" + (f" {quote(a['label'])}" if a.get("label") else "")
    if cmd.verb == "label":
        col = f" {a['color']}" if a.get("color") else ""
        return f"label {a['x']} {a['y']}{col} {quote(a['text'])}"
    if cmd.verb == "polyline":
        coords = " ".join(f"{px} {py}" for px, py in a.get("points", ()))
        col = f" {a['color']}" if a.get("color") else ""
        return f"polyline {coords}{col}"
    if cmd.verb == "circle":
        return f"circle {a['x']} {a['y']} {a['r']}"
    if cmd.verb == "arrow":
        return f"arrow {a['x1']} {a['y1']} {a['x2']} {a['y2']}"
    return cmd.raw


def grid_to_frame(cmd: Command, width: int, height: int) -> Command:
    """Convert a command written on the 0-1000 grid to frame pixels.

    Points, inspect and highlight sizes are scaled; a circle's radius is
    scaled by the mean of the frame's width and height (the grid stretches
    the two axes differently). Scroll amounts (DX DY) stay as they are, since
    the grammar defines them as an amount to scroll, not a place.
    """
    if cmd.verb not in COORD_VERBS:
        return cmd
    a = dict(cmd.args)
    if a.get("rel") and "x" in a and "y" in a:
        rx = bool(a.get("rel_x", True))
        ry = bool(a.get("rel_y", True))
        a["x"] = round(a["x"] / GRID * width) if rx else grid_to_px(a["x"], width)
        a["y"] = round(a["y"] / GRID * height) if ry else grid_to_px(a["y"], height)
    else:
        for kx, ky in (("x", "y"), ("x1", "y1"), ("x2", "y2")):
            if kx in a:
                a[kx], a[ky] = grid_to_px(a[kx], width), grid_to_px(a[ky], height)
        if a.get("waypoints"):
            a["waypoints"] = [(grid_to_px(px, width), grid_to_px(py, height)) for px, py in a["waypoints"]]
        if a.get("points"):
            a["points"] = [(grid_to_px(px, width), grid_to_px(py, height)) for px, py in a["points"]]
    if cmd.verb in {"inspect", "highlight"}:
        a["w"], a["h"] = grid_len_to_px(a["w"], width), grid_len_to_px(a["h"], height)
    if cmd.verb == "circle":
        a["r"] = grid_len_to_px(a["r"], round((width + height) / 2))
    out = Command(cmd.verb, a, cmd.raw, cmd.index, source=cmd.raw)
    out.raw = format_command(out)
    return out


@dataclass
class LineParser:
    """Feed streamed text; get complete, validated commands back immediately.

    `width`/`height` are the frame's pixel size. With `space="norm1000"` the
    model's numbers are read on a 0-1000 grid and converted to that size.
    """

    width: int | None = None
    height: int | None = None
    buffer: str = ""
    count: int = 0
    in_fence: bool = False
    prose: list[str] = field(default_factory=list)
    space: str = PIXELS
    elements: Any = None  # the element table shown to the model this turn

    def __post_init__(self) -> None:
        if self.space not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {self.space!r}; use one of {COORDINATE_SPACES}")
        if self.space == NORM1000 and not (self.width and self.height and self.width > 0 and self.height > 0):
            # Without the frame size, grid points cannot be converted and
            # would reach the client as if they were pixels.
            raise ValueError(f"{NORM1000} needs the frame width and height, got {self.width}x{self.height}")

    def feed(self, chunk: str) -> list[Parsed]:
        self.buffer += chunk
        out: list[Parsed] = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            out.extend(self._line(line))
        return out

    def flush(self) -> list[Parsed]:
        line, self.buffer = self.buffer, ""
        return self._line(line) if line.strip() else []

    def _line(self, line: str) -> list[Parsed]:
        stripped = line.strip()
        if stripped.startswith("```"):
            self.in_fence = not self.in_fence
            rest = stripped.lstrip("`").strip()
            # ```text  -> language tag, ignore; ```click 1 2``` -> command
            if not rest or re.fullmatch(r"[A-Za-z0-9_-]+", rest) and rest.lower() not in VERBS:
                return []
            line = rest
        if self.space == NORM1000:
            # Validate on the grid (0..1000 inclusive), then convert.
            p = parse_line(line, width=GRID + 1, height=GRID + 1, index=self.count, elements=self.elements)
            if isinstance(p, Command):
                p = grid_to_frame(p, self.width, self.height)
        else:
            p = parse_line(line, width=self.width, height=self.height, index=self.count, elements=self.elements)
        if p is None:
            if stripped:
                self.prose.append(stripped)
            return []
        self.count += 1
        return [p]


def parse_all(text: str, *, width: int | None = None, height: int | None = None, space: str = PIXELS,
              elements=None) -> list[Parsed]:
    p = LineParser(width=width, height=height, space=space, elements=elements)
    return p.feed(text) + p.flush()


def coordinate_space(provider, override: str | None = None) -> str:
    """The space a planner writes coordinates in: `override` (config) when it
    names a space, else the provider's own `coordinate_space`, else pixels."""
    if override and override != "auto":
        if override not in COORDINATE_SPACES:
            raise ValueError(f"unknown coordinate space {override!r}; use auto or one of {COORDINATE_SPACES}")
        return override
    space = getattr(provider, "coordinate_space", PIXELS)
    return space if space in COORDINATE_SPACES else PIXELS


def model_space(model: str) -> str:
    """Convention by model id, for adapters that serve many vendors' models."""
    return NORM1000 if "gemini" in model.lower() else PIXELS

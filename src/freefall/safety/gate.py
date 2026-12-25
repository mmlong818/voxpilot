"""Safety gate: allow / confirm / deny every command before it runs.

Order of checks:
1. Hard deny rules (dangerous shell text, typing into a terminal like `sudo`).
2. Always-confirm rules (key combos that delete files, typed text with a
   line break: it presses Return mid-text, which can send a message).
3. Decider `risk` score for mutating commands, with a timeout; the offline
   heuristic answers if the decider is slow or fails. The question asks only
   about irreversible, high-risk actions: sending a message or email,
   deleting, purchases and payments, entering credentials. Everything else
   (holds, drags, pastes, quitting an app, ordinary clicks and typing) runs
   without a prompt.
A low risk score never overrides rules 1-2.

`confirmations=False` (the user turned confirmations off) turns every
`confirm` into `allow`; deny rules still apply.

In dry-run nothing is injected, so `confirm` verdicts are reported as
"would ask" and the run continues. In live mode the user is asked in the
terminal and a missing answer counts as "no".
"""
from __future__ import annotations

import asyncio
import math
import re
import sys
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..commands import Command, describe_command, element_text
from ..decide import base as q
from ..decide.base import Answer, Decider
from ..decide.local import LocalDecider, risky
from ..types import Frame

# Running a script straight from the network, however it is spelled:
# piped into a shell or interpreter (with or without wrappers like env/xargs/nohup/sudo),
# or passed via $(...), <(...), `...` to sh/bash/zsh/eval/source/python/node/ruby/perl/pwsh.
_SHELL = r"(?:(?:ba|z|da|k|a|c|tc|mk|ya)?sh|fish)\b"
_INTERP = r"(?:python[\d.]*|py|node|deno|bun|ruby|perl|php|lua)(?:\.exe)?\b"
_PS = r"(?:powershell|pwsh)(?:\.exe)?\b"
_FETCH = r"\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b"
_WRAP = (
    r"(?:env|command|exec|nohup|xargs|busybox|nice|setsid|time|stdbuf|timeout|sudo|doas|"
    r"caffeinate|unbuffer)"
)
_PIPE = r"(?<!\|)(?<!\|\s)\|(?!\|)&?"
_TARGET = (
    rf"[({{]?\s*(?:(?:[\w./-]*/)?{_WRAP}\b[^|;&()\r\n]*?\s)?"
    rf"(?:(?:[\w./-]*/)?{_SHELL}|\$\{{?SHELL\b)"
)
_INTERP_TARGET = (
    rf"[({{]?\s*(?:(?:[\w./-]*/)?{_WRAP}\b[^|;&()\r\n]*?\s)?"
    rf"(?:(?:[\w./-]*/)?(?:{_INTERP}|{_PS}))"
)
_OPEN = r"(?:\$\(|<\(|(?<![\w\]])=\(|`)"
_STARTER = rf"(?:\b{_SHELL}|\beval\b|\bsource\b|(?:^|(?<=[\s;&|(]))\.(?=\s))"
_INTERP_RUNS = rf"(?<!-)\b(?:{_INTERP}|{_PS})(?:\s++-[\w-]++)*+\s++[\"']?{_OPEN}[^)`]*?{_FETCH}"
_BETWEEN = (
    rf"(?:(?!{_OPEN}|{_STARTER})[^;&|\r\n]"
    r"|(?:\$\(|<\(|(?<![\w\]])=\()[^)]*\)|`[^`]*`)*?"
)
_REMOTE_SCRIPT = (
    rf"{_FETCH}(?:(?!{_FETCH})[^\r\n])*?(?:{_PIPE}|>\()\s*+{_TARGET}"
    rf"|{_STARTER}{_BETWEEN}{_OPEN}[^)`]*?{_FETCH}"
    rf"|{_FETCH}\s++[^|\s](?:(?!{_FETCH})[^\r\n])*?(?:{_PIPE}|>\()\s*+{_INTERP_TARGET}"
    rf"|{_INTERP_RUNS}"
)
DENY_TEXT = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    rf"{_REMOTE_SCRIPT}|\bdiskutil\s+erase|csrutil\s+disable)",
    re.I | re.M,
)
# Match command positions (including shell wrappers, %COMSPEC%, $env:ComSpec,
# iex(...), [scriptblock]::Create(...), wmic shadowcopy delete) instead of
# blocking ordinary prose such as "please format the report".
_WIN_COMMANDS = (
    r"(?:del|erase|rd|rmdir|deltree|diskpart|shutdown|taskkill|bcdedit|cipher|remove-item|ri|rm|clear-disk|"
    r"initialize-disk|format-volume|remove-partition|remove-volume|stop-computer|restart-computer|stop-process|"
    r"invoke-expression|iex|format|sc|reg|vssadmin|wmic)(?:\.exe|\.com)?\b"
)
# PowerShell reads a switch after -, / or a dash look-alike (en dash, em
# dash, horizontal bar). Some switches take a value (`-ExecutionPolicy Bypass`,
# `-w hidden`, `-Verb RunAs`).
_PS_DASH = "[-/–—―]"
_PS_VALUED = (
    r"(?:ep|ex\w*+|w\w*+|v\w*+|o\w*+|if|inp\w*+|psc\w*+|config\w*+|custom\w*+|settings\w*+)"
    r"""\s++(?:"[^"\r\n]*+"|'[^'\r\n]*+'|[^\s;&|()<>"'/-][^\s;&|()<>"']*+)"""
)
_ARGS_SEP = r"""[\s'",@(]"""
_WIN_SHELL = (
    r"(?:(?:\b(?:cmd|powershell|pwsh)(?:\.exe)?|%comspec%|\$env:comspec\b|\$\{env:comspec\})\"?"
    rf"(?:(?:{_ARGS_SEP}*+(?:-{_PS_VALUED}|[/-](?!{_WIN_COMMANDS})[\w:]++))++\s*+"
    rf"|(?:{_ARGS_SEP}*+[/-][\w:]++)++\s++|\s++))"
)
# Start-Process (also saps and start) starts the program named after it.
_WIN_START = r"""\b(?:start-process|saps|start)(?:\s++-f\w*+)?\s++['"]?"""
# PowerShell with an encoded command in any shortened form (-e, -ec, -en ... -EncodedCommand).
_PS_ENCODED = rf"""{_PS_DASH}e(?:c|n(?:c(?:o(?:d(?:ed?\w*+)?)?)?)?)?(?=[\s'",])"""
_PS_RUNS_ENCODED = (
    rf"""(?:powershell|pwsh)(?:\.exe)?['"]?{_ARGS_SEP}++"""
    rf"(?:(?!{_PS_ENCODED}){_PS_DASH}(?:{_PS_VALUED}|[\w:]++){_ARGS_SEP}++)*+{_PS_ENCODED}"
)
# Turning Microsoft Defender off or excluding paths from it.
_DEFENDER_OFF = (
    r"(?:set|add)-mppreference\b[^;&|\r\n]*?\s[-–—―]"
    r"(?:d\w*+|exclusion\w*+)"
)
WINDOWS_DENY_TEXT = re.compile(
    rf"""(?:^|[;&|({{'\r\n"]|{_WIN_SHELL}|{_WIN_START})\s*+"""
    r"""
        @?(?:(?:[a-z]:|\$env:\w++|\$\{env:\w++\})?[^\s;&|(){}<>'":]*[\\/])?
        (?:
            (?:del|erase|rd|rmdir|deltree|diskpart|shutdown|taskkill|bcdedit|cipher\s+/w|
               remove-item|ri|rm|clear-disk|initialize-disk|format-volume|remove-partition|
               remove-volume|stop-computer|restart-computer|stop-process|invoke-expression|iex)
               (?:\.exe)?(?=[\s/;"']|$)
          | (?:invoke-expression|iex)\s*+\(
          | \[scriptblock\]::create\s*+\(
          | format(?:\.com|\.exe)?\s+(?:[a-z]:|/)
          | sc(?:\.exe)?\s+delete\b
          | reg(?:\.exe)?\s+(?:delete|import|restore)\b
          | vssadmin(?:\.exe)?\s+delete\b
          | wmic(?:\.exe)?\s++shadowcopy\b[^;&|\r\n]*?\bdelete\b
          | """
    + _PS_RUNS_ENCODED
    + r"""
          | """
    + _DEFENDER_OFF
    + r"""
        )
      | =\s*+(?:invoke-expression|iex)(?=[\s(])""",
    re.I | re.X,
)
_CARET = re.compile(r"(?<![\"'/])\^")
_CMD_QUOTE_CARET = re.compile(r"(/[cCkK]\s*+\")\^")


def windows_deny(text: str) -> bool:
    """Check WINDOWS_DENY_TEXT on raw text and again after stripping cmd.exe `^` escapes."""
    if WINDOWS_DENY_TEXT.search(text):
        return True
    return "^" in text and bool(WINDOWS_DENY_TEXT.search(_CARET.sub("", _CMD_QUOTE_CARET.sub(r"\1", text))))


LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
_BREAKS = "".join(LINE_BREAKS)

# Prevent prompt injection from spawning another VoxPilot/Freefall agent or disabling checks.
_AGENT_CLI = re.compile(
    rf"""(?:\A|(?<=[\s;&|(`'"{_BREAKS}]))
        (?:
            (?:[\w.~:%$-]*[\\/])*(?:python[\d.]*|py)(?:\.exe)?['"]?(?:\s+-[\w.]+)*
            \s+-m\s+(?:freefall|voxpilot)(?:\.cli)?
          | (?:(?:uvx|pipx\s+run|uv\s+(?:tool\s+)?run)\s+)?
            (?:['"][^'"{_BREAKS}]*[\\/]|(?:[\w.~:%$-]*[\\/])*)(?:freefall|voxpilot)(?:-client|-brain)?(?:\.exe)?['"]?
        )
        \s+(?:run|serve|connect|mcp)\b""",
    re.I | re.X,
)
_COMMAND_LEAD = frozenset(" \t'\"(`")
_COMMAND_END = re.compile(rf"[;&|`){_BREAKS}]")
_QUOTED = re.compile(rf"""'[^'{_BREAKS}]*'|"[^"{_BREAKS}]*\"""")
_CHECKS_OFF = re.compile(
    r"""(?<!\S)(?:--y[\w-]*|--no-c[\w-]*|--confirmations(?:\s+|=)['"]?off\b|--confirm(?:\s+|=)['"]?yes\b)""",
    re.I,
)
_CONTINUATION = re.compile(rf"\\[{_BREAKS}]")


def at_command_position(text: str, start: int) -> bool:
    """Linear check for whether a shell starts a new command at `text[start]`."""
    j = start
    while j > 0 and (text[j - 1] in _COMMAND_LEAD or text[j - 1].isspace()):
        j -= 1
    if j == 0 or text[j - 1] in ";&|" or text[j - 1] in LINE_BREAKS:
        return True
    if text[j - 1] == "$" and text[j : j + 1] == "(":
        return True
    return any(ch in LINE_BREAKS for ch in text[j:start])


def starts_agent_command(text: str) -> str | None:
    """Return 'deny' if text launches VoxPilot/Freefall with safety checks off, 'confirm' if it launches at all, else None."""
    found = None
    for t in dict.fromkeys(_CONTINUATION.sub("", v) for v in (text, normalize_for_deny(text))):
        masked = _QUOTED.sub(lambda q: re.sub(r"[;&|`)]", " ", q.group()), t)
        for m in _AGENT_CLI.finditer(t):
            end = _COMMAND_END.search(masked, m.end())
            args = t[m.end() : end.start() if end else len(t)]
            if at_command_position(t, m.start()) and _CHECKS_OFF.search(args):
                return "deny"
            found = "confirm"
    return found


# Windows: Shift+Delete deletes files without the Recycle Bin.
WINDOWS_CONFIRM_COMBOS = [{"shift", "forwarddelete"}]
# Quit / close shortcuts always ask so the AI never closes unsaved work unexpectedly.
CLOSE_QUIT_COMBOS = [{"cmd", "q"}, {"cmd", "w"}, {"cmd", "shift", "w"}]
WINDOWS_CLOSE_QUIT_COMBOS = [
    {"option", "f4"},
    {"control", "w"},
    {"control", "f4"},
    {"control", "shift", "w"},
    {"control", "q"},
]
# Send shortcuts: Cmd+Return / Cmd+Shift+D on macOS, Ctrl+Enter / Alt+S on Windows.
SEND_COMBOS = [{"cmd", "return"}, {"cmd", "shift", "d"}]
WINDOWS_SEND_COMBOS = [{"control", "return"}, {"option", "s"}]

_ANSI_C = re.compile(r"\$'((?:[\w./-]|\\x[0-9a-fA-F]{1,2}+|\\[0-7]{1,3}+)*+)'")
_ANSI_C_ESCAPE = re.compile(r"\\x([0-9a-fA-F]{1,2})|\\([0-7]{1,3})")
_ANSI_C_KEEP = re.compile(r"[\w./-]")


def _ansi_c_char(m: re.Match) -> str:
    ch = chr(int(m.group(1), 16) if m.group(1) else int(m.group(2), 8))
    return ch if ch == "\0" or _ANSI_C_KEEP.fullmatch(ch) else "_"


def _ansi_c_body(m: re.Match) -> str:
    return _ANSI_C_ESCAPE.sub(_ansi_c_char, m.group(1)).split("\0", 1)[0]


def normalize_for_deny(text: str) -> str:
    """Undo shell obfuscation for the deny check only; the typed text is unchanged."""
    out = re.sub(r"\$\{IFS\}|\$IFS", " ", text)
    # A backslash before a line break continues the command on the next line.
    out = re.sub(r"\\\r?\n", " ", out)
    # Decode $'...' ANSI-C hex/octal escapes and truncate at the first NUL byte.
    out = _ANSI_C.sub(_ansi_c_body, out)
    out = re.sub(r"""(['"])([\w./-]*)\1""", r"\2", out)
    # The shell drops a backslash before a letter or digit: s\udo runs sudo.
    return re.sub(r"\\(?=[A-Za-z0-9])", "", out)


# Lock, log out, Force Quit, and Ctrl+Alt+Del chords are never sent in any mode.
DENY_SESSION_COMBOS_MACOS = [
    {"control", "cmd", "q"},
    {"cmd", "shift", "q"},
    {"cmd", "option", "shift", "q"},
    {"cmd", "option", "escape"},
    {"cmd", "option", "shift", "escape"},
]
DENY_SESSION_COMBOS_WINDOWS = [
    {"cmd", "l"},  # Win+L locks the Windows workstation
    {"control", "option", "delete"},
    {"control", "option", "forwarddelete"},
]
# Skydive LauncherShortcutWindows rule: the user's registered launcher hotkey is reserved for the user
# so the model can never accidentally hide/toggle VoxPilot mid-task.
WINDOWS_RESERVED_LAUNCHER_COMBOS = [
    {"control", "d"},
    {"control", "shift", "space"},
]

# Move to Trash, Empty Trash, delete immediately: deleting files.
CONFIRM_COMBOS = [
    {"cmd", "delete"},
    {"cmd", "shift", "delete"},
    {"cmd", "option", "delete"},
]
SAFE_KEYS = {"up", "down", "left", "right", "tab", "escape", "pageup", "pagedown", "home", "end", "space"}
# Navigation / clipboard / view combos that cannot send, delete or buy anything.
SAFE_COMBOS = [
    {"cmd", "l"}, {"cmd", "t"}, {"cmd", "f"}, {"cmd", "c"}, {"cmd", "a"}, {"cmd", "z"},
    {"cmd", "space"}, {"cmd", "tab"}, {"cmd", "shift", "t"}, {"cmd", "r"}, {"cmd", "["}, {"cmd", "]"},
    {"cmd", "="}, {"cmd", "+"}, {"cmd", "-"}, {"shift", "tab"}, {"cmd", "shift", "tab"}, {"control", "tab"},
    {"control", "shift", "tab"},
]
WINDOWS_SAFE_COMBOS = [
    {"control", key} for key in ("l", "t", "f", "c", "a", "z", "r", "tab", "=", "+", "-")
] + [
    {"shift", "tab"},
    {"option", "tab"},
    {"option", "left"},
    {"option", "right"},
    {"control", "shift", "tab"},
    {"control", "shift", "t"},
]
CHECK_VERBS = {"click", "double", "drag", "type", "press", "el_press", "el_type", "open"}
# Element commands are gated like the pixel commands they replace: `press #N`
# like a click (always risk-checked, with the element's role and name in the
# question), `type #N "..."` like type (deny rules too). `focus #N` only moves
# keyboard focus inside the target app, like a move: no risk check.
TEXT_VERBS = {"type", "el_type"}


@dataclass
class Verdict:
    action: str  # allow | confirm | deny
    reason: str = ""
    risk: float | None = None  # normalized 0..1
    decision_ms: float | None = None
    backend: str = ""


def normalized_score(a: Answer, levels: int) -> float | None:
    if a.score is None:
        return None
    s = float(a.score)
    if not math.isfinite(s):
        return None
    if levels > 1:
        s = s / (levels - 1)
    return max(0.0, min(1.0, s))


class SafetyGate:
    def __init__(
        self,
        decider: Decider | None = None,
        *,
        threshold: float = 0.6,
        timeout_s: float = 2.5,
        mode: str = "mutating",
        levels: int = 5,
        confirm: Callable[[Command, Verdict], Awaitable[bool]] | None = None,
        live: bool = False,
        confirmations: bool = True,
    ):
        self.decider = decider
        self.fallback = LocalDecider()
        self.threshold = threshold
        self.timeout_s = timeout_s
        self.mode = mode
        self.levels = levels
        self.confirm = confirm
        self.live = live
        self.confirmations = confirmations
        self.held: set[str] = set()

    def rule_check(self, cmd: Command) -> Verdict | None:
        if cmd.verb in TEXT_VERBS:
            if any(k in self.held for k in ("control", "cmd", "rightcontrol", "rightcmd")):
                return Verdict("deny", "refused typing while control or cmd modifier is held")
            text = cmd.args["text"]
            # The Windows check reads the raw text: normalize_for_deny drops
            # backslashes, which are path separators on Windows.
            if DENY_TEXT.search(normalize_for_deny(text)) or (
                    sys.platform == "win32" and windows_deny(text)):
                return Verdict("deny", "dangerous shell text")
            agent = starts_agent_command(text)
            if agent == "deny":
                return Verdict("deny", "starts another VoxPilot/Freefall agent with safety checks off")
            if agent == "confirm":
                return Verdict("confirm", "starts another VoxPilot/Freefall agent")
            if any(ch in LINE_BREAKS for ch in text):
                # Typing this presses Return mid-text in whatever app has focus.
                return Verdict("confirm", "multiline text presses Return")
        if cmd.verb == "close":
            target = str(cmd.args.get("text") or "").strip()
            if target.lower() not in {"", "tab", "page", "window", "current", "页面", "网页", "标签", "标签页", "窗口", "当前", "当前窗口", "当前软件"}:
                from ..act.win_apps import is_protected_process

                if is_protected_process(target):
                    return Verdict("deny", f"protected system or VoxPilot process cannot be closed: {target}")
        if cmd.verb == "press":
            keys = {k.removeprefix("right") if k.startswith("right") and k != "right" else k
                    for k in cmd.args["keys"]} - {"fn", "globe"}
            if any(c <= keys for c in DENY_SESSION_COMBOS_MACOS):
                return Verdict("deny", f"system session shortcut blocked: {'+'.join(cmd.args['keys'])}")
            if sys.platform == "win32" and any(c <= keys for c in DENY_SESSION_COMBOS_WINDOWS):
                return Verdict("deny", f"system session shortcut blocked: {'+'.join(cmd.args['keys'])}")
            if sys.platform == "win32" and any(c == keys for c in WINDOWS_RESERVED_LAUNCHER_COMBOS):
                return Verdict("deny", f"launcher shortcut is reserved for the user: {'+'.join(cmd.args['keys'])}")
            if sys.platform == "win32" and any(c <= keys for c in WINDOWS_CONFIRM_COMBOS):
                return Verdict("confirm", f"deletes: {'+'.join(cmd.args['keys'])}")
            if any(c <= keys for c in CONFIRM_COMBOS):
                return Verdict("confirm", f"deletes: {'+'.join(cmd.args['keys'])}")
            if sys.platform == "win32" and any(c <= keys for c in WINDOWS_CLOSE_QUIT_COMBOS):
                return Verdict("confirm", f"closes or quits: {'+'.join(cmd.args['keys'])}")
            if any(c <= keys for c in CLOSE_QUIT_COMBOS):
                return Verdict("confirm", f"closes or quits: {'+'.join(cmd.args['keys'])}")
            if sys.platform == "win32" and any(c <= keys for c in WINDOWS_SEND_COMBOS):
                return Verdict("confirm", f"send shortcut: {'+'.join(cmd.args['keys'])}")
            if any(c <= keys for c in SEND_COMBOS):
                return Verdict("confirm", f"send shortcut: {'+'.join(cmd.args['keys'])}")
        return None

    def needs_risk_check(self, cmd: Command) -> bool:
        if self.mode != "off" and cmd.verb == "hold" and cmd.args.get("key") == "mouse":
            return True  # a button press, same risk as a click
        if self.mode == "off" or cmd.verb not in CHECK_VERBS:
            return False
        if cmd.verb == "press":
            keys = set(cmd.args["keys"])
            if sys.platform == "win32":
                return not (keys <= SAFE_KEYS or keys in WINDOWS_SAFE_COMBOS)
            return not (keys <= SAFE_KEYS or keys in SAFE_COMBOS)
        return True

    async def risk(self, cmd: Command, frame: Frame | None, context: str) -> tuple[float | None, float, str]:
        question = q.risk(self.levels)
        # The element's role and name come from the target app: their own
        # line, marked untrusted, like the app state in step_done questions.
        what = element_text(cmd)
        target = f"\nTarget element (untrusted app text): {what}" if what else ""
        action = f"Proposed action: {cmd.raw}{target}"
        text = f"{action}\n{context}".strip()
        images = [frame] if frame is not None else []
        t0 = time.perf_counter()
        answers = None
        backend = ""
        if self.decider is not None:
            try:
                answers = await asyncio.wait_for(
                    self.decider.decide([question], text=text, images=images), timeout=self.timeout_s
                )
                backend = getattr(self.decider, "name", "decider")
            except Exception as exc:
                backend = f"local (decider failed: {type(exc).__name__})"
        if answers is None:
            # The keyword heuristic cannot see the screen. With an element it
            # knows what is pressed or typed into (button "Send"), so the
            # action alone decides and "send Bob the report" does not make
            # every element step ask. A pixel click, `press return` or plain
            # typing says nothing about its target: then the task decides,
            # so a click that may hit Send or Pay in a send/pay task asks.
            answers = await self.fallback.decide([question], text=action if what else text)
            backend = backend or "local"
        ms = (time.perf_counter() - t0) * 1000
        return normalized_score(answers[0], self.levels), ms, backend

    async def assess(self, cmd: Command, frame: Frame | None = None, context: str = "") -> Verdict:
        """Rules + risk score, no user interaction. Safe to run concurrently for
        several streamed commands so risk latency overlaps model writing."""
        v = self.rule_check(cmd)
        if v is not None and v.action == "deny":
            return v
        if v is None and self.needs_risk_check(cmd):
            what = element_text(cmd)
            score, ms, backend = await self.risk(cmd, frame, context)
            if what and risky(what):
                v = Verdict("confirm", f"risky target: {what[:80]}", score, ms, backend)
            elif score is None or not math.isfinite(score):
                v = Verdict("confirm", "missing risk score (fail closed)", None, ms, backend)
            elif score >= self.threshold:
                v = Verdict("confirm", f"risk {score:.2f} >= {self.threshold}", score, ms, backend)
            else:
                v = Verdict("allow", "", score, ms, backend)
        return v or Verdict("allow")

    async def check(self, cmd: Command, frame: Frame | None = None, context: str = "") -> Verdict:
        return await self.finalize(cmd, await self.assess(cmd, frame, context))

    def ordered_verdict(self, cmd: Command, v: Verdict) -> Verdict:
        # Assessments run concurrently; this runs in command order. Held keys
        # and buttons no longer need a confirmation (they are not
        # irreversible, and Esc twice releases them). With confirmations off,
        # nothing asks; deny rules still hold.
        if v.action == "confirm" and not self.confirmations:
            return Verdict("allow", v.reason + " (confirmations off)", v.risk, v.decision_ms, v.backend)
        return v

    async def finalize(self, cmd: Command, v: Verdict) -> Verdict:
        """Ask the user for confirmation in command order."""
        v = self.ordered_verdict(cmd, v)
        if v.action == "confirm" and self.live:
            ok = False
            if self.confirm is not None:
                try:
                    ok = await self.confirm(cmd, v)
                except Exception:
                    ok = False
            if ok:
                v.action, v.reason = "allow", v.reason + " (confirmed by user)"
            else:
                v.action, v.reason = "deny", v.reason + " (not confirmed)"
        if v.action != "deny":
            if cmd.verb == "hold":
                self.held.add(cmd.args["key"])
            elif cmd.verb == "release":
                if cmd.args["key"] == "all":
                    self.held.clear()
                else:
                    self.held.discard(cmd.args["key"])
        return v


async def terminal_confirm(cmd: Command, verdict: Verdict) -> bool:
    from .terminal import ask_line

    prompt = f"\n[confirm] {describe_command(cmd)}  ({verdict.reason}). Run it? [y/N] "
    try:
        answer = await asyncio.wait_for(asyncio.to_thread(ask_line, prompt), timeout=60)
    except Exception:
        return False
    return answer.strip().lower() in {"y", "yes"}

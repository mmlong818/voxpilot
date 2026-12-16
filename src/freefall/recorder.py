"""Watch-Me-Do ("我做一遍你看") Demonstration Recorder for VoxPilot.

Listens passively to the existing read-only OS input hook while the user performs
a workflow normally, turns clicks / double-clicks / shortcuts / scrolls into:
  1. Compact, replayable routine steps (validated by `parse_line`), and
  2. Rich per-app skill memory (`controls` + `working_tactics`) in `AppMemoryStore`.

Privacy guarantees (non-negotiable):
- NEVER records plain typed characters, passwords, or private text (only records
  modifier shortcuts like `ctrl+s`, `ctrl+e`, `alt+f4`, and special keys like
  `enter`/`tab`/`f2`/`f5`).
- Strictly skips VoxPilot's own floating pill window and any UIA control whose
  role is `password` or whose label looks sensitive.
- Ignores all `OUR_TAG` synthetic events.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .app_notes import app_key
from .commands import Rejected, parse_line
from .memory import _is_sensitive_label

MAX_RECORDED_STEPS = 25

# Windows virtual-key codes for shortcuts & special navigation keys.
_MODIFIER_VKS: dict[int, str] = {
    0x11: "ctrl",
    0xA2: "ctrl",
    0xA3: "ctrl",
    0x12: "alt",
    0xA4: "alt",
    0xA5: "alt",
    0x10: "shift",
    0xA0: "shift",
    0xA1: "shift",
    0x5B: "win",
    0x5C: "win",
}

_SPECIAL_VKS: dict[int, str] = {
    0x0D: "enter",
    0x09: "tab",
    0x08: "backspace",
    0x2E: "delete",
    0x20: "space",
    0x21: "pageup",
    0x22: "pagedown",
    0x23: "end",
    0x24: "home",
    0x25: "left",
    0x26: "up",
    0x27: "right",
    0x28: "down",
    0x70: "f1",
    0x71: "f2",
    0x72: "f3",
    0x73: "f4",
    0x74: "f5",
    0x75: "f6",
    0x76: "f7",
    0x77: "f8",
    0x78: "f9",
    0x79: "f10",
    0x7A: "f11",
    0x7B: "f12",
}


def vk_to_key_name(vk: int) -> str | None:
    """Convert a Windows VK code into a VoxPilot key name (only for shortcuts/special keys)."""
    if vk in _SPECIAL_VKS:
        return _SPECIAL_VKS[vk]
    if 0x30 <= vk <= 0x39:  # 0-9
        return chr(vk)
    if 0x41 <= vk <= 0x5A:  # A-Z
        return chr(vk).lower()
    return None


@dataclass
class RecordedStep:
    line: str
    app: str = ""
    control_label: str = ""
    control_role: str = ""
    ts: float = field(default_factory=time.time)


class DemoRecorder:
    """Passive, privacy-safe demonstration recorder powered by read-only OS hooks."""

    def __init__(
        self,
        *,
        app_resolver: Callable[[], str] | None = None,
        coord_mapper: Callable[[int, int], tuple[int, int] | None] | None = None,
        control_inspector: Callable[[int, int], dict[str, Any] | None] | None = None,
        on_change: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._app_resolver = app_resolver
        self._coord_mapper = coord_mapper
        self._control_inspector = control_inspector
        self._on_change = on_change
        self._lock = threading.Lock()
        self._active = False
        self._name = ""
        self._started_at = 0.0
        self._steps: list[RecordedStep] = []
        self._apps_seen: list[str] = []
        self._held_mods: set[str] = set()
        self._last_click: tuple[float, int, int, str] | None = None
        self._last_app: str = ""

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    def start(self, name: str = "") -> dict[str, Any]:
        with self._lock:
            self._active = True
            self._name = (name or "").strip()[:60]
            self._started_at = time.time()
            self._steps = []
            self._apps_seen = []
            self._held_mods = set()
            self._last_click = None
            self._last_app = ""
            state = self._state_locked()
        self._emit(state)
        return state

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            self._active = False
            self._steps = []
            self._held_mods = set()
            state = self._state_locked()
        self._emit(state)
        return state

    def state(self) -> dict[str, Any]:
        with self._lock:
            return self._state_locked()

    def _state_locked(self, *, saved_routine: str = "") -> dict[str, Any]:
        return {
            "recording": self._active,
            "name": self._name,
            "steps_count": len(self._steps),
            "apps": list(self._apps_seen[:6]),
            "preview_steps": [s.line for s in self._steps[-8:]],
            "saved_routine": saved_routine,
        }

    def _emit(self, st: dict[str, Any]) -> None:
        if self._on_change:
            try:
                self._on_change(st)
            except Exception:
                pass

    def _safe_app(self) -> str:
        if not self._app_resolver:
            return ""
        try:
            name = (self._app_resolver() or "").strip()
        except Exception:
            return ""
        low = name.lower()
        if any(k in low for k in ("voxpilot", "tauri")):
            return ""
        return name

    def _append_step_locked(self, step: RecordedStep) -> None:
        if len(self._steps) >= MAX_RECORDED_STEPS:
            return
        parsed = parse_line(step.line)
        if parsed is None or isinstance(parsed, Rejected):
            return
        step.line = parsed.raw
        if step.app and step.app not in self._apps_seen:
            self._apps_seen.append(step.app)
            if self._last_app and app_key(self._last_app) != app_key(step.app):
                # Note app switch so replay activates the next app cleanly
                open_cmd = parse_line(f'open "{step.app}"')
                if open_cmd is not None and not isinstance(open_cmd, Rejected) and len(self._steps) < MAX_RECORDED_STEPS:
                    self._steps.append(RecordedStep(line=open_cmd.raw, app=step.app))
        if step.app:
            self._last_app = step.app
        if len(self._steps) < MAX_RECORDED_STEPS:
            self._steps.append(step)

    def feed_event(
        self,
        kind: str,
        *,
        vk: int | None = None,
        x: int | None = None,
        y: int | None = None,
        delta: int = 0,
        now: float | None = None,
    ) -> bool:
        """Ingest one read-only OS input event. Returns True if a step was recorded/updated."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if not self._active:
                return False

            # Track held modifiers on key_down / key_up
            if kind == "key_up" and vk is not None:
                mod = _MODIFIER_VKS.get(vk)
                if mod:
                    self._held_mods.discard(mod)
                return False

            if kind == "key_down" and vk is not None:
                mod = _MODIFIER_VKS.get(vk)
                if mod:
                    self._held_mods.add(mod)
                    return False
                if vk == 0x1B:  # Esc reserved for kill switch / cancel
                    return False
                key_name = vk_to_key_name(vk)
                if not key_name:
                    return False
                # Privacy: ONLY record shortcuts with ctrl/alt/win OR special keys (enter/tab/f1-f12/arrows).
                # Plain alphanumeric typing is intentionally NEVER recorded!
                has_chord_mod = bool(self._held_mods & {"ctrl", "alt", "win"})
                is_special = vk in _SPECIAL_VKS and key_name not in {"space", "backspace"}
                if not has_chord_mod and not is_special:
                    return False
                app = self._safe_app()
                if not app and self._app_resolver is not None:
                    return False
                mods = [m for m in ("ctrl", "alt", "shift", "win") if m in self._held_mods]
                chord = "+".join([*mods, key_name])
                self._append_step_locked(RecordedStep(line=f"press {chord}", app=app))
                st = self._state_locked()
                self._emit(st)
                return True

            if kind in ("left_down", "right_down") and x is not None and y is not None:
                app = self._safe_app()
                if not app and self._app_resolver is not None:
                    return False
                mapped = self._coord_mapper(x, y) if self._coord_mapper else (x, y)
                if mapped is None:
                    return False
                mx, my = max(0, int(mapped[0])), max(0, int(mapped[1]))

                ctrl_label = ""
                ctrl_role = ""
                if self._control_inspector:
                    try:
                        info = self._control_inspector(x, y)
                        if isinstance(info, dict):
                            role = str(info.get("role") or "").lower()
                            label = str(info.get("label") or info.get("title") or "").strip()
                            if role != "password" and label and not _is_sensitive_label(label):
                                ctrl_label = label[:48]
                                ctrl_role = role[:24]
                    except Exception:
                        pass

                # Upgrade two rapid nearby left-clicks into `double x y`
                if kind == "left_down" and self._last_click is not None:
                    prev_t, px, py, prev_app = self._last_click
                    if (
                        ts - prev_t <= 0.42
                        and abs(mx - px) <= 10
                        and abs(my - py) <= 10
                        and prev_app == app
                        and self._steps
                        and self._steps[-1].line.startswith("click ")
                    ):
                        self._steps[-1].line = f"double {mx} {my}"
                        self._last_click = None
                        st = self._state_locked()
                        self._emit(st)
                        return True

                verb = "right" if kind == "right_down" else "click"
                self._append_step_locked(
                    RecordedStep(
                        line=f"{verb} {mx} {my}",
                        app=app,
                        control_label=ctrl_label,
                        control_role=ctrl_role,
                    )
                )
                self._last_click = (ts, mx, my, app) if kind == "left_down" else None
                st = self._state_locked()
                self._emit(st)
                return True

            if kind == "scroll" and delta != 0:
                app = self._safe_app()
                if not app and self._app_resolver is not None:
                    return False
                direction = "up" if delta > 0 else "down"
                # Coalesce consecutive scrolls in the same direction
                if self._steps and self._steps[-1].line.startswith(f"scroll {direction}"):
                    return False
                self._append_step_locked(RecordedStep(line=f"scroll {direction} 3", app=app))
                st = self._state_locked()
                self._emit(st)
                return True

            return False

    def stop_and_commit(
        self,
        *,
        data_dir: str | Any,
        name: str = "",
        save_routine: bool = True,
    ) -> dict[str, Any]:
        """Stop recording, distill all demonstrated steps into AppMemoryStore & RoutineStore."""
        with self._lock:
            self._active = False
            steps = list(self._steps)
            apps_seen = list(self._apps_seen)
            final_name = (name or self._name or "").strip()[:60]
            if not final_name:
                if apps_seen:
                    final_name = f"{apps_seen[0]} 示范操作"
                else:
                    final_name = "示范快捷剧本"

        # Build clean replayable step list (prepend open "<first_app>" if known)
        replay_lines: list[str] = []
        if apps_seen:
            first_open = parse_line(f'open "{apps_seen[0]}"')
            if first_open is not None and not isinstance(first_open, Rejected):
                replay_lines.append(first_open.raw)
        for st in steps:
            if st.line not in replay_lines or not st.line.startswith("open "):
                replay_lines.append(st.line)
        replay_lines = replay_lines[:MAX_RECORDED_STEPS]

        # 1. Always distill demonstrated controls & proven tactics into AppMemoryStore
        if steps:
            try:
                from .memory import get_memory_hub

                hub = get_memory_hub(data_dir)
                by_app: dict[str, list[RecordedStep]] = {}
                for st in steps:
                    if st.app:
                        by_app.setdefault(st.app, []).append(st)
                for app_name, app_steps in by_app.items():
                    ctrl_dicts = [
                        {"role": s.control_role or "button", "title": s.control_label, "x": 0, "y": 0, "w": 0, "h": 0}
                        for s in app_steps
                        if s.control_label
                    ]
                    if ctrl_dicts:
                        hub.apps.record_elements(app_name, ctrl_dicts)
                    for s in app_steps:
                        ctx = f"用户示范：{final_name}" + (f"（{s.control_label}）" if s.control_label else "")
                        hub.apps.record_action_outcome(app_name, s.line, succeeded=True, context=ctx)
            except Exception:
                pass

        # 2. Save as 0ms/$0 Routine if requested and non-empty
        saved_routine = ""
        if save_routine and replay_lines:
            try:
                from .routines import RoutineStore

                RoutineStore.in_data_dir(data_dir).save(final_name, [final_name], replay_lines)
                saved_routine = final_name
            except Exception:
                saved_routine = ""

        with self._lock:
            self._steps = []
            self._apps_seen = []
            self._held_mods = set()
            result = {
                "recording": False,
                "name": final_name,
                "steps_count": len(replay_lines),
                "apps": apps_seen[:6],
                "preview_steps": replay_lines[:8],
                "saved_routine": saved_routine,
            }
        self._emit(result)
        return result

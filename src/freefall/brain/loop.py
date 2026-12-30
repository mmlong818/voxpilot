"""The planner loop.

Per turn: take the newest frame, build context, stream the model, parse each
complete line and push it onto a dispatch queue while the model keeps
writing. A single dispatcher task runs safety -> executor in order. After the
stream ends, wait for the screen to react, then start the next turn with the
newest frame, held modifiers and confirmed commands.
"""
from __future__ import annotations

import asyncio
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, TextIO, Protocol

from ..act.events import HeldState, OSEvent
from ..act.executor import ExecResult
from ..act.mapping import Mapping
from ..clock import ActionTiming, SessionClock
from ..commands import (
    GUIDE_VERBS, MAX_LABEL_CHARS, MUTATING, NORM1000, Command, LineParser, Rejected, coordinate_space, element_name,
    parse_line, quote,
)
from ..decide import base as dq
from ..decide.base import Decider
from ..providers.base import Message, Provider
from ..safety.gate import SafetyGate, Verdict
from ..safety.killswitch import KillSwitch
from ..tasks import TaskStore
from ..telemetry import Telemetry
from ..types import Frame
from .prompt import build_context, native_computer_system_prompt, system_prompt

DEICTIC = re.compile(r"\b(this|that|these|those|here|there|it)\b", re.I)


@dataclass
class BrainConfig:
    max_turns: int = 6
    max_seconds: float = 120.0
    max_tokens: int = 600
    frames_per_turn: int = 1
    app_response_timeout_s: float = 1.5
    dry_run: bool = True
    verify_done: bool = True
    done_threshold: float = 0.5  # step_done below this: keep going, or report unverified
    # After a turn that acted but did not say done, ask step_done about the
    # whole task while the next planner turn starts; at or above this the task
    # ends verified and that turn's commands never run. None disables it.
    early_done_threshold: float | None = 0.8
    replan_check: bool | None = None  # default: on in live mode only
    replan_min_area: float = 0.02  # changes smaller than this share of the frame never trigger needs_replan
    show_events: bool = True
    # How the planner writes X Y: "auto" (the provider's convention), "pixels"
    # or "norm1000" (a 0-1000 grid, converted to the frame's pixels).
    coordinate_space: str = "auto"
    # Guide mode: the teaching prompt, and every line outside GUIDE_VERBS is
    # refused here before the safety gate or the client sees it. A turn that
    # does not ask to inspect ends the run: the user acts next.
    guide: bool = False
    # Background mode: input goes to one app's pid, so global shortcuts
    # (Spotlight, the app switcher) never reach the system. They are refused
    # here with feedback to use `open "App"`, and the rest of that turn is
    # skipped: its typing would land in the target app instead.
    background: bool = False
    # Loop guard: halt cleanly when consecutive clicks/presses leave the screen
    # unchanged (or hammer the exact same pixel) instead of burning API credits.
    loop_guard_limit: int = 3
    loop_guard_radius_px: int = 24
    # Long-task checkpointing & automatic context compaction (Skydive TaskCheckpoint parity).
    checkpoint_every_turns: int = 8
    compact_confirmed_after: int = 16


# Shortcuts the system handles, not the app in front (macOS names).
GLOBAL_COMBOS = [
    {"cmd", "space"}, {"cmd", "option", "space"}, {"control", "space"},
    {"cmd", "tab"}, {"cmd", "shift", "tab"},
]


def global_shortcut(cmd: Command) -> bool:
    """True for a `press` of a system-wide shortcut such as cmd+space."""
    if cmd.verb != "press":
        return False
    keys = {k.removeprefix("right") if k.startswith("right") and k != "right" else k for k in cmd.args["keys"]}
    return keys in GLOBAL_COMBOS


_GENERIC_BROWSER_TERMS: frozenset[str] = frozenset(
    {"浏览器", "默认浏览器", "网页浏览器", "browser", "web browser"}
)
_BROWSER_APPS: frozenset[str] = frozenset(
    {
        "msedge", "edge", "microsoft edge", "微软浏览器",
        "chrome", "google chrome", "谷歌浏览器",
        "firefox", "火狐", "brave", "opera", "vivaldi", "arc", "360se", "qqbrowser", "quark",
    }
)
_SAME_APP_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"msedge", "edge", "microsoft edge", "微软浏览器"}),
    frozenset({"chrome", "google chrome", "谷歌浏览器"}),
    frozenset({"firefox", "火狐", "火狐浏览器"}),
    frozenset({"计算器", "calculator", "calc", "calculatorapp", "applicationframehost"}),
    frozenset({"记事本", "notepad"}),
    frozenset({"画图", "paint", "mspaint"}),
    frozenset({"资源管理器", "文件资源管理器", "文件夹", "explorer"}),
    frozenset({"微信", "wechat", "weixin"}),
    frozenset({"企业微信", "企微", "wxwork"}),
    frozenset({"钉钉", "dingtalk"}),
    frozenset({"飞书", "feishu", "lark"}),
    frozenset({"邮箱", "邮件", "mail", "outlook", "olk", "hxmail", "foxmail", "mailmaster", "网易邮箱大师", "thunderbird"}),
    frozenset({"终端", "terminal", "windowsterminal", "wt", "powershell"}),
    frozenset({"设置", "系统设置", "settings", "systemsettings", "applicationframehost"}),
)


def same_app(opened: str, front: str) -> bool:
    """Is `front` (the frontmost app's name) what `open "opened"` asked for?
    Loose: "Chrome" matches "Google Chrome"; generic "浏览器" matches Edge/Chrome/Firefox;
    specific "Google Chrome" does NOT match "msedge"; "计算器" matches CalculatorApp."""
    a = opened.strip().lower().removesuffix(".app").removesuffix(".exe").strip()
    b = front.strip().lower().removesuffix(".app").removesuffix(".exe").strip()
    if not (a and b):
        return False
    if a in b or b in a or b in {"finder", "explorer"}:
        return True
    if a in _GENERIC_BROWSER_TERMS and (b in _BROWSER_APPS or any(g in b for g in _BROWSER_APPS if len(g) >= 2)):
        return True
    for group in _SAME_APP_GROUPS:
        a_hit = a in group or any(g in a for g in group if len(g) >= 2)
        b_hit = b in group or any(g in b for g in group if len(g) >= 2)
        if a_hit and b_hit:
            return True
    return False


@dataclass
class RunResult:
    status: str  # done | unverified | max_turns | timeout | stopped | error
    summary: str = ""
    turns: int = 0
    commands: int = 0
    timings: list[ActionTiming] = field(default_factory=list)
    error: str | None = None
    verified_p: float | None = None  # step_done probability when the model said done
    evidence_receipt: str = ""  # NOCA Control #5 auditable completion evidence summary


class Printer:
    def __init__(self, clock: SessionClock, out: TextIO | None = None):
        self.clock = clock
        self.out = out or sys.stdout

    def __call__(self, msg: str) -> None:
        self.out.write(f"[{self.clock.now():7.3f}] {msg}\n")
        self.out.flush()

    def raw(self, msg: str) -> None:
        self.out.write(msg + "\n")
        self.out.flush()


def _mono_to_session(clock: SessionClock, mono: float | None) -> float | None:
    return None if mono is None else clock.from_mono(mono)


class FrameSource(Protocol):
    def latest(self, n: int = 1) -> list[Frame]: ...
    def newest(self) -> Frame | None: ...
    async def wait_first(self, timeout: float = 5) -> Frame | None: ...
    async def wait_change_after(self, t: float, timeout: float) -> Frame | None: ...


class CommandSink(Protocol):
    held: HeldState
    killswitch: KillSwitch
    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult: ...
    def release_all(self) -> list[OSEvent]: ...


class Brain:
    def __init__(
        self,
        *,
        provider: Provider,
        decider: Decider | None,
        ring: FrameSource,
        executor: CommandSink,
        gate: SafetyGate,
        clock: SessionClock,
        telemetry: Telemetry | None = None,
        tasks: TaskStore | None = None,
        killswitch: KillSwitch | None = None,
        config: BrainConfig | None = None,
        printer: Printer | Callable[[str], None] | None = None,
        cursor: Callable[[], tuple[float, float]] | None = None,
        ax_chain: Callable[[float, float], list] | None = None,
        user_idle: Callable[[], float] | None = None,
        pointer=None,
        elements=None,
        on_progress: Callable[[dict], object] | None = None,
        region_grabber: Callable[[Frame, tuple[int, int, int, int]], object] | None = None,
        before_turn: Callable[[Frame], object] | None = None,
        checkpoint_store=None,
        checkpoint_key: str | None = None,
    ):
        self.provider = provider
        # Pointer lane for `point "..."` lines; None = not available here.
        self.pointer = pointer
        # Accessibility element tables from the client (elements.ElementStore);
        # None = no tables here, coordinates only.
        self.elements = elements
        self.table = None  # the table shown to the model this turn
        self.decider = decider
        self.ring = ring
        self.space = coordinate_space(provider, (config or BrainConfig()).coordinate_space)
        self.executor = executor
        self.gate = gate
        self.clock = clock
        self.telemetry = telemetry
        self.tasks = tasks or TaskStore()
        self.killswitch = killswitch or executor.killswitch
        self.cfg = config or BrainConfig()
        self.print = printer or Printer(clock)
        self.cursor = cursor
        self.ax_chain = ax_chain
        self.user_idle = user_idle
        self.on_progress = on_progress
        self.region_grabber = region_grabber
        self.before_turn = before_turn
        self.checkpoint_store = checkpoint_store
        self.checkpoint_key = checkpoint_key
        self._compacted_steps_count = 0
        self.confirmed: list[str] = []
        self.feedback: list[str] = []
        self.transcript: list[str] = []
        self.hints: list[str] = []
        self.timings: list[ActionTiming] = []
        self.extra_images: list[Frame] = []
        self.interrupted = asyncio.Event()
        self._interrupt_reason: str = ""
        self.task_from_partial = False
        self._done_summary: str | None = None
        self._last_dispatch_t: float | None = None
        self._last_mutating_cmd: Command | None = None
        self._last_mutating_before_frame: Frame | None = None
        self._watchers: list[asyncio.Task] = []  # app-response clocks, outlive their turn
        self._hold: asyncio.Event | None = None  # set = the next turn's commands may run
        self._turn_mutated = False
        self.last_point = None  # PointResult of the last `point` line
        self._inspected = False  # guide: this turn asked to inspect, so another turn follows
        self._showed = False  # guide: this turn had a line that was not refused
        self._refused_turn = False  # background: a global shortcut was refused, skip the rest of the turn
        self._opened: str | None = None  # name of the last `open "..."` that ran
        self.said: list[str] = []  # say lines, in order (guide answers, follow-up context)
        self._stale_action_streak: int = 0
        self._last_click_xy: tuple[float, float] | None = None
        self._same_spot_streak: int = 0
        self._loop_guard_reason: str | None = None
        self._recoveries: int = 0
        self._current_turn: int = 0
        # NOCA Controls #3 & #5: in-flight reconciliation ledger for irreversible actions.
        self._inflight_ledger: list[dict] = []
        self._reconciled_seq: int = 0

    def _maybe_checkpoint(self, turn: int, *, status: str = "active", force: bool = False) -> None:
        """Save structured long-task progress and compact older confirmed steps before context bloats."""
        periodic = (
            turn > 0
            and self.cfg.checkpoint_every_turns > 0
            and turn % self.cfg.checkpoint_every_turns == 0
        )
        over_limit = (
            self.cfg.compact_confirmed_after > 0
            and len(self.confirmed) > self.cfg.compact_confirmed_after
        )
        if not (force or periodic or over_limit):
            return
        if self.checkpoint_store is not None and self.checkpoint_key:
            try:
                active = self.tasks.active()
                task_notes = list(self.tasks.notes(active.id)) if active is not None else []
                findings = task_notes + list(self.said[-3:])
                self.checkpoint_store.save_checkpoint(
                    self.checkpoint_key,
                    goal=getattr(self, "task", "") or (active.title if active else ""),
                    turn=turn,
                    completed_steps=list(self.confirmed),
                    findings=findings,
                    status=status,
                )
            except Exception:
                pass
        if not force and over_limit:
            keep = 6
            dropped = [c for c in self.confirmed[:-keep] if not c.startswith("[checkpoint turn ")]
            self._compacted_steps_count += len(dropped)
            header = (
                f"[checkpoint turn {turn}: {self._compacted_steps_count} earlier steps completed "
                f"and saved; continue without repeating them]"
            )
            self.confirmed = [header, *self.confirmed[-keep:]]
            self._log(
                "checkpoint_compacted",
                turn=turn,
                compacted=self._compacted_steps_count,
                kept=keep,
            )
        if not force and periodic:
            self.feedback.append(
                'Checkpoint reminder: several turns have elapsed on this task. Use note "..." to record key '
                "findings if more steps remain, and continue without repeating completed work."
            )

    def _emit_progress(
        self,
        summary: str,
        *,
        step: int | None = None,
        status: str = "running",
        strategy: str = "",
    ) -> None:
        cb = self.on_progress
        if cb is None:
            return
        payload = {
            "step": max(1, int(step if step is not None else max(1, self._current_turn))),
            "max_steps": max(1, int(self.cfg.max_turns)),
            "summary": str(summary)[:120],
            "status": status,
        }
        if strategy:
            payload["strategy"] = strategy[:80]
        try:
            res = cb(payload)
            if asyncio.iscoroutine(res):
                asyncio.create_task(res)
        except Exception:
            pass

    # ------------------------------------------------------------------ utils
    def _log(self, type_: str, **fields) -> None:
        if self.telemetry:
            self.telemetry.event(type_, **fields)

    def interrupt(self, reason: str = "user input") -> None:
        """Called from the input monitor (any thread) when the user takes over."""
        self._interrupt_reason = reason
        self.interrupted.set()
        self._log("interrupt", reason=reason)

    def steer(self, instruction: str) -> None:
        """Live Codex-style mid-task redirection: inject new guidance and replan immediately."""
        text = (instruction or "").strip()
        if not text:
            return
        self.transcript.append(text)
        self.feedback.append(
            f"LIVE USER STEERING (apply immediately on the latest screenshot, overriding earlier assumptions if conflicting): {text!r}"
        )
        if getattr(self, "task", None) and text not in self.task:
            self.task = f"{self.task}（实时补充：{text}）"
        self._log("steer", text=text[:300])
        self.interrupt("user_steer")

    def add_utterance(self, text: str) -> None:
        """Final transcript. If the task started from a partial, upgrade it."""
        self.transcript.append(text)
        if self.task_from_partial and getattr(self, "task", None):
            self.task_from_partial = False
            if text.strip() != self.task.strip():
                self.feedback.append(f"The user finished speaking; full request: {text!r}")
                self.task = text

    def _cursor_px(self, frame: Frame) -> tuple[int, int] | None:
        if not self.cursor or frame.display is None:
            return None
        try:
            gx, gy = self.cursor()
        except Exception:
            return None
        return Mapping.for_frame(frame).to_shot(gx, gy)

    async def _decide(self, questions, *, text: str, images=()) -> list | None:
        if self.decider is None:
            return None
        t0 = time.perf_counter()
        try:
            answers = await asyncio.wait_for(self.decider.decide(questions, text=text, images=list(images)), 8.0)
        except Exception as exc:
            self.print(f"decide {','.join(q.name for q in questions)} failed: {type(exc).__name__}: {str(exc)[:120]}")
            self._log("decision_error", questions=[q.name for q in questions], error=str(exc)[:300])
            return None
        ms = (time.perf_counter() - t0) * 1000
        self._log(
            "decision",
            backend=getattr(self.decider, "name", ""),
            ms=round(ms, 1),
            answers=[{k: v for k, v in a.__dict__.items() if v is not None} for a in answers],
        )
        return answers

    # --------------------------------------------------------------- grounding
    async def ground_target(self, utterance: str, frame: Frame) -> None:
        """Resolve 'this/that' to an AX element near the cursor via `target`."""
        if not DEICTIC.search(utterance) or not self.ax_chain or not self.cursor or frame.display is None:
            return
        try:
            gx, gy = self.cursor()
            chain = self.ax_chain(gx, gy)
        except Exception:
            return
        labels, seen = [], set()
        for el in chain:
            lbl = el.label()
            if lbl not in seen:
                seen.add(lbl)
                labels.append((lbl, el))
        if len(labels) < 2:
            if labels:
                self.hints.append(f"Element under the cursor: {labels[0][0]}")
            return
        answers = await self._decide(
            [dq.target([l for l, _ in labels])], text=f"User said: {utterance}", images=[frame]
        )
        if not answers or answers[0].choice is None:
            return
        el = dict(labels)[answers[0].choice]
        m = Mapping.for_frame(frame)
        center = m.to_shot(el.x + el.w / 2, el.y + el.h / 2) if el.w else None
        if center and self.space == NORM1000:
            center = (round(center[0] * 1000 / frame.width), round(center[1] * 1000 / frame.height))
        where = f" at {center[0]} {center[1]}" if center else ""
        self.hints.append(f"User most likely means: {answers[0].choice}{where}")
        self.print(f"target -> {answers[0].choice}{where}")

    # ---------------------------------------------------------------- dispatch
    def refuses(self, cmd: Command) -> bool:
        """Guide mode never acts: True for every line it does not allow.
        Background mode: True for global shortcuts and the rest of their turn."""
        if self.cfg.background and (self._refused_turn or global_shortcut(cmd)):
            return True
        return self.cfg.guide and cmd.verb not in GUIDE_VERBS

    def _refuse(self, cmd: Command, timing: ActionTiming, assessment: asyncio.Task | None) -> None:
        if assessment is not None:
            assessment.cancel()
        timing.dispatched_t = self.clock.now()
        timing.extra["verdict"] = "deny"
        if not self.cfg.guide:
            # Background: never a `done` from a turn whose plan could not run.
            if self._refused_turn:
                self.confirmed.append(f"{cmd.as_written} (skipped: an earlier line was refused)")
            else:
                self._refused_turn = True
                self.confirmed.append(f"{cmd.as_written} (refused: background mode)")
                self.feedback.append(
                    f"{cmd.as_written} refused: in Background mode keys reach only the app in front, so system "
                    "shortcuts like Spotlight (cmd+space) and the app switcher (cmd+tab) do nothing. "
                    'To launch or switch to an app write open "App Name". The rest of that turn was skipped.')
                self.print(f"  REFUSED {cmd.raw}: background mode")
                self._log("background_refused", line=cmd.raw)
            self._finish_timing(timing)
            return
        self.confirmed.append(f"{cmd.as_written} (refused: guide mode never acts)")
        self.feedback.append(f"{cmd.as_written} refused: Guide mode never acts. Show it with point, circle or arrow "
                             "and let the user do it.")
        self.print(f"  REFUSED {cmd.raw}: guide mode")
        self._log("guide_refused", line=cmd.raw)
        self._finish_timing(timing)

    def _snap(self, cmd: Command) -> Command:
        """`point X Y` on an element of this turn's table becomes `point #N`:
        the client then flies to the element's exact frame (re-read when it
        runs) instead of the model's pixel guess. The smallest element under
        the point wins; with none, the pixel point stays."""
        table = self.table
        if table is None or cmd.verb != "point_at":
            return cmd
        x, y = cmd.args["x"], cmd.args["y"]
        hits = [(el["w"] * el["h"], n, el) for n, el in table.elements.items()
                if el["x"] <= x < el["x"] + el["w"] and el["y"] <= y < el["y"] + el["h"]]
        if not hits:
            return cmd
        _, n, el = min(hits, key=lambda h: (h[0], h[1]))
        label = cmd.args.get("label") or element_name(el)[:MAX_LABEL_CHARS]
        line = f"point #{n}" + (f" {quote(cmd.args['label'])}" if cmd.args.get("label") else "")
        return Command("el_point", {"el": n, "element": el, "table": table.table, "label": label}, line, cmd.index,
                       source=cmd.as_written)

    _PRE_DISPATCH_BLOCK_PREFIXES = (
        "stale_target",
        "observation_stale",
        "user_took_control",
        "app_cage_blocked",
        "elevated_window",
        "dry_run_only",
        "guide_mode",
        "background_uia_unsupported",
        "reconciliation_required",
    )

    def _is_irreversible_action(self, cmd: Command, verdict: Verdict) -> bool:
        """True for actions that may cause real external or irreversible side effects (NOCA Control #3)."""
        if cmd.verb not in MUTATING:
            return False
        if verdict.action == "confirm":
            return True
        if verdict.risk is not None and verdict.risk >= 0.5:
            return True
        from ..decide.local import risky

        if risky(cmd.as_written):
            return True
        el = cmd.args.get("element")
        if isinstance(el, dict):
            label = " ".join(str(el.get(k) or "") for k in ("name", "title", "value", "role"))
            if risky(label):
                return True
        if cmd.verb == "press":
            keys = {str(k).lower() for k in cmd.args.get("keys", ())}
            if (keys & {"return", "enter", "delete", "backspace"}) and risky(getattr(self, "task", "")):
                return True
        return False

    def _uncertain_actions(self) -> list[dict]:
        return [e for e in self._inflight_ledger if e.get("status") == "uncertain"]

    async def _dispatch(self, cmd: Command, timing: ActionTiming, frame: Frame, assessment: asyncio.Task | None = None) -> None:
        if self.killswitch.stopped or self.interrupted.is_set():
            self.confirmed.append(f"{cmd.as_written} (skipped: interrupted)")
            if assessment is not None:
                assessment.cancel()
            return
        if self.refuses(cmd):
            self._refuse(cmd, timing, assessment)
            return
        self._showed = True
        if cmd.verb == "inspect":
            self._inspected = True
            self._reconciled_seq = max(self._reconciled_seq, frame.seq)
        cmd = self._snap(cmd)
        if cmd.verb == "point":
            if assessment is not None:
                assessment.cancel()  # each line the pointer returns is gated on its own
            await self._point(cmd, timing, frame)
            return
        if cmd.verb == "note":
            self.tasks.note(cmd.args["text"])
        elif cmd.verb == "task":
            self._task_cmd(cmd)
        elif cmd.verb == "say":
            self.print(f'say: "{cmd.args["text"]}"')
            self.said.append(cmd.args["text"])
        elif cmd.verb == "inspect":
            self._inspect(cmd, frame)
        elif cmd.verb == "done":
            self._done_summary = cmd.args["text"] or "done"

        if assessment is None:
            context = f"Task: {self.task}\nRecent: {'; '.join(self.confirmed[-4:])}"
            assessment = asyncio.ensure_future(self.gate.assess(cmd, frame, context))
        verdict: Verdict = await self.gate.finalize(cmd, await assessment)
        timing.extra["verdict"] = verdict.action
        if verdict.risk is not None:
            timing.extra["risk"] = round(verdict.risk, 3)
            timing.extra["risk_ms"] = round(verdict.decision_ms or 0, 1)
            timing.extra["risk_backend"] = verdict.backend
        if verdict.action == "deny":
            timing.dispatched_t = self.clock.now()
            self.confirmed.append(f"{cmd.as_written} (denied: {verdict.reason})")
            self.print(f"  DENIED {cmd.raw}: {verdict.reason}")
            self._finish_timing(timing)
            return
        if self.killswitch.stopped or self.interrupted.is_set():
            timing.dispatched_t = self.clock.now()
            timing.extra["error"] = "stopped"
            self.confirmed.append(f"{cmd.as_written} (skipped: stopped)")
            self._finish_timing(timing)
            return

        # NOCA Control #3: Refuse blind replay of an irreversible action whose prior
        # execution outcome is still uncertain until a fresher observation is inspected.
        if not self.cfg.dry_run and cmd.verb in MUTATING:
            for u in self._uncertain_actions():
                if u["cmd"] == cmd.as_written and frame.seq <= u["frame_seq"] and self._reconciled_seq <= u["frame_seq"]:
                    err = "reconciliation_required: 不可逆操作结果未确认，禁止盲目重复执行，请先核对最新屏幕"
                    timing.dispatched_t = self.clock.now()
                    timing.extra["error"] = err
                    self.confirmed.append(f"{cmd.as_written} (blocked: {err})")
                    self.feedback.append(
                        f"RECONCILIATION REQUIRED: Blocked blind replay of {cmd.as_written!r}. "
                        "Inspect a newer screenshot first to confirm whether the earlier attempt already took effect, "
                        "or inform the user via say."
                    )
                    self._log("reconciliation_blocked", cmd=cmd.as_written, entry_id=u["id"])
                    self._finish_timing(timing)
                    return

        ledger_entry: dict | None = None
        if not self.cfg.dry_run and self._is_irreversible_action(cmd, verdict):
            ledger_entry = {
                "id": len(self._inflight_ledger) + 1,
                "turn": timing.turn,
                "cmd": cmd.as_written,
                "status": "in_flight",
                "frame_seq": frame.seq,
                "started_t": self.clock.now(),
            }
            self._inflight_ledger.append(ledger_entry)

        try:
            res = await self.executor.execute(cmd, frame)
        except BaseException:
            if ledger_entry is not None:
                ledger_entry["status"] = "uncertain"
                ledger_entry["error"] = "interrupted_in_flight"
                self._log("inflight_uncertain", entry=dict(ledger_entry))
            raise

        if ledger_entry is not None:
            if res.error is None:
                ledger_entry["status"] = "dispatched"
                ledger_entry["posted_t"] = res.posted_t
            else:
                err_s = str(res.error)
                clean_pre_dispatch = (
                    err_s.startswith(self._PRE_DISPATCH_BLOCK_PREFIXES)
                    and not getattr(res, "injected", False)
                    and res.posted_t is None
                )
                if clean_pre_dispatch:
                    ledger_entry["status"] = "aborted_pre_dispatch"
                else:
                    ledger_entry["status"] = "uncertain"
                    ledger_entry["error"] = err_s
                    self.feedback.append(
                        f"RECONCILIATION REQUIRED (Irreversible Action In-Flight): {cmd.as_written!r} ended with "
                        f"an uncertain outcome ({err_s}). Do NOT blindly repeat/replay it! First inspect the latest "
                        "screenshot to verify whether it already took effect, or ask the user via say."
                    )
                    self._log("inflight_uncertain", entry=dict(ledger_entry))

        timing.dispatched_t = res.posted_t if res.posted_t is not None else self.clock.now()
        if cmd.verb in MUTATING:
            self._last_dispatch_t = timing.dispatched_t
            self._last_mutating_cmd = cmd if res.error is None else None
            self._last_mutating_before_frame = frame if res.error is None else None
            if not self.cfg.dry_run and res.error is None:
                if cmd.verb in ("click", "double") and "x" in cmd.args and "y" in cmd.args:
                    cx, cy = float(cmd.args["x"]), float(cmd.args["y"])
                    radius = float(self.cfg.loop_guard_radius_px)
                    if (
                        self._last_click_xy is not None
                        and abs(cx - self._last_click_xy[0]) <= radius
                        and abs(cy - self._last_click_xy[1]) <= radius
                    ):
                        self._same_spot_streak += 1
                    else:
                        self._same_spot_streak = 1
                        self._last_click_xy = (cx, cy)
                else:
                    self._same_spot_streak = 0
                    self._last_click_xy = None
        status = "ok" if res.error is None else f"error: {res.error}"
        if self.cfg.dry_run and res.events:
            status = "ok, simulated"
        if verdict.action == "confirm":
            status += ", would ask user" if self.cfg.dry_run else ""
        self.confirmed.append(f"{cmd.as_written} ({status})")
        self._report(cmd, res.events, verdict, timing)
        if cmd.verb == "open" and res.error is None:
            self._opened = cmd.args["text"]
        if res.error:
            timing.extra["error"] = res.error
            self.feedback.append(f"{cmd.as_written} failed: {res.error}")
        self._finish_timing(timing)

    async def _point(self, cmd: Command, timing: ActionTiming, frame: Frame) -> None:
        """Hand one instruction to the pointer lane; gate and run each line it returns."""
        timing.extra["verdict"] = "allow"
        if self.pointer is None:
            timing.dispatched_t = self.clock.now()
            timing.extra["error"] = "no_pointer"
            self.confirmed.append(f"{cmd.raw} (error: no pointer lane)")
            self.feedback.append("point is unavailable here: it needs FREEFALL_POINTER and a client with a target app. "
                                 "Use click/move/scroll lines instead.")
            self._finish_timing(timing)
            return
        sub_index = 0

        async def dispatch(line: str) -> bool:
            nonlocal sub_index
            if self.killswitch.stopped or self.interrupted.is_set():
                return False
            f = self.ring.newest() or frame
            sub = parse_line(line, width=f.width, height=f.height)
            if not isinstance(sub, Command) or sub.verb == "point":
                return False
            sub_index += 1
            now = self.clock.now()
            t = ActionTiming(timing.turn, timing.index, f"{line}  [point {sub_index}]", f.t, now, now, now, now)
            self.print(f"  point -> {line}")
            await self._dispatch(sub, t, f)
            last = self.timings[-1] if self.timings else None
            return last is t and t.extra.get("verdict") != "deny" and not t.extra.get("error")

        instruction = cmd.args["text"]
        self.print(f"point: {instruction!r} -> {self.pointer.name}")
        result = await self.pointer.point(
            instruction,
            frames=self.ring,
            dispatch=dispatch,
            should_stop=lambda: self.killswitch.stopped or self.interrupted.is_set(),
            stop_after_press=self.cfg.dry_run,
        )
        timing.dispatched_t = self.clock.now()
        summary = result.summary()
        self.print(f"  {summary}")
        self.confirmed.append(f"{cmd.raw} ({summary})")
        if result.status not in ("done", "pressed"):
            self.feedback.append(f"{cmd.raw} ended: {result.status} {result.detail}".strip())
        if result.status in ("error", "stopped"):
            timing.extra["error"] = f"point_{result.status}"
        self._log("point", instruction=instruction, status=result.status, detail=result.detail, steps=result.steps,
                  step_ms=[round(v, 1) for v in result.step_ms], inference_ms=[round(v, 1) for v in result.inference_ms],
                  setup_ms=round(result.setup_ms, 1), first_press_ms=result.first_press_ms, lines=result.lines)
        self.last_point = result
        self._finish_timing(timing)

    def _report(self, cmd: Command, events: list[OSEvent], verdict: Verdict, timing: ActionTiming) -> None:
        gate = verdict.action
        if verdict.risk is not None:
            gate += f" risk={verdict.risk:.2f} ({verdict.backend}, {verdict.decision_ms:.0f} ms)"
        if verdict.action == "confirm":
            gate += f" [{verdict.reason}]"
        evs = " ".join(e.describe() for e in events if e.kind != "sleep")
        if self.cfg.show_events and evs:
            prefix = "would post" if self.cfg.dry_run else "posted"
            self.print(f"  {prefix}: {evs}")
        self.print(f"  gate: {gate} | {timing.format()}")

    def _finish_timing(self, timing: ActionTiming) -> None:
        self.timings.append(timing)

    def _task_cmd(self, cmd: Command) -> None:
        op = cmd.args["op"]
        if op == "add":
            t = self.tasks.add(cmd.args["text"])
            self.feedback.append(f"task #{t.id} added ({t.status})")
        elif op == "activate":
            ok = self.tasks.activate(cmd.args["id"])
            self.feedback.append(f"task #{cmd.args['id']} {'activated' if ok else 'not found'}")
        elif op == "done":
            ok = self.tasks.done(cmd.args["id"])
            self.feedback.append(f"task #{cmd.args['id']} {'done' if ok else 'not found'}")

    def _inspect(self, cmd: Command, frame: Frame) -> None:
        """Grab a crisp close-up of the region for the next turn (native-DPI lossless PNG when available)."""
        from io import BytesIO

        from PIL import Image

        from ..capture.gate import downscale, encode_png

        a = cmd.args
        try:
            # Pad tiny crops symmetrically around their center so surrounding labels/digits are never clipped.
            x0 = max(0, int(a["x"]))
            y0 = max(0, int(a["y"]))
            w = max(1, int(a["w"]))
            h = max(1, int(a["h"]))
            min_w = min(frame.width, 240)
            min_h = min(frame.height, 140)
            if w < min_w:
                cx = x0 + w // 2
                x0 = max(0, min(frame.width - min_w, cx - min_w // 2))
                w = min_w
            if h < min_h:
                cy = y0 + h // 2
                y0 = max(0, min(frame.height - min_h, cy - min_h // 2))
                h = min_h
            box = (x0, y0, min(frame.width, x0 + w), min(frame.height, y0 + h))

            native_used = False
            crop: Image.Image | None = None
            if self.region_grabber is not None:
                try:
                    grabbed = self.region_grabber(frame, box)
                    if isinstance(grabbed, Image.Image) and grabbed.width > 0 and grabbed.height > 0:
                        crop = grabbed
                        native_used = True
                except Exception:
                    crop = None

            if crop is None:
                img = Image.open(BytesIO(frame.jpeg))
                crop = img.crop(box)

            # Cap huge crops at 960px; gently LANCZOS-upscale tiny crops up to 2x (max 760px) for legibility.
            long_edge = max(crop.width, crop.height, 1)
            if long_edge > 960:
                crop = downscale(crop, 960)
            elif long_edge < 420:
                scale = min(2.2, 760 / long_edge)
                crop = crop.resize(
                    (max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
                    Image.Resampling.LANCZOS,
                )

            png_bytes = encode_png(crop)
            self.extra_images.append(
                Frame(
                    jpeg=png_bytes,
                    width=crop.width,
                    height=crop.height,
                    t=frame.t,
                    label=f"inspect {box}",
                )
            )
            mode_note = "native full-DPI lossless PNG" if native_used else "lossless PNG zoom"
            self.feedback.append(
                f"inspect {box}: crisp {crop.width}x{crop.height} {mode_note} attached (second image)"
            )
        except Exception as exc:
            self.feedback.append(f"inspect failed: {exc}")
        if self.ax_chain and frame.display is not None:
            gx, gy = Mapping.for_frame(frame).to_global(a["x"] + a["w"] / 2, a["y"] + a["h"] / 2)
            try:
                chain = self.ax_chain(gx, gy)
            except Exception:
                chain = []
            if chain:
                self.feedback.append("AX at inspect center: " + " < ".join(e.label() for e in chain[:3]))

    # -------------------------------------------------------------- app watch
    async def _watch_app_response(self, timing: ActionTiming) -> None:
        if timing.dispatched_t is None:
            return
        f = await self.ring.wait_change_after(timing.dispatched_t, self.cfg.app_response_timeout_s)
        if f is not None:
            timing.app_response_t = f.t
            timing.extra["app_frame_seq"] = f.seq

    # ------------------------------------------------------------------- turn
    async def _turn(self, turn: int) -> tuple[int, bool]:
        """Run one planner turn. Returns (#commands, stopped_early)."""
        frames = self.ring.latest(self.cfg.frames_per_turn)
        frame = frames[-1]
        if self.before_turn is not None:
            try:
                res = self.before_turn(frame)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                pass
        # The element table read for this frame (the client sends it just
        # after the frame); none when the client sends no tables or its newest
        # one is for another frame size.
        self.table = await self.elements.wait_for(frame.seq, frame.width, frame.height) if self.elements else None
        table = self.table
        request_t = self.clock.now()
        obs_t = max(frame.t, frame.meta.get("verified_t", frame.t))
        # feedback clock: this request includes the frames that showed earlier effects
        for t in self.timings:
            if t.app_response_t is not None and t.feedback_t is None and t.extra.get("app_frame_seq", 1 << 30) <= frame.seq:
                t.feedback_t = request_t
        cursor_px = self._cursor_px(frame)
        a = self.tasks.active()
        native_cua = bool(getattr(self.provider, "uses_native_computer_tool", False)) and not self.cfg.guide
        context = build_context(
            task=self.task,
            frame=frame,
            turn=turn,
            max_turns=self.cfg.max_turns,
            held=self.executor.held.describe(),
            confirmed=self.confirmed,
            feedback=self.feedback,
            tasks_summary=self.tasks.summary(),
            notes=self.tasks.notes(a.id if a else None),
            transcript=self.transcript,
            cursor_px=cursor_px,
            hints=self.hints,
            dry_run=self.cfg.dry_run,
            space=self.space,
            elements=table.lines(self.space) if table else None,
            elements_truncated=bool(table and table.truncated),
            guide=self.cfg.guide,
            background=self.cfg.background,
            native_computer=native_cua,
        )
        self.feedback = []
        images = list(frames) + self.extra_images
        self.extra_images = []
        if native_cua:
            prompt = native_computer_system_prompt(background=self.cfg.background)
        else:
            prompt = system_prompt(self.space, pointer=self.pointer is not None and not self.cfg.guide, elements=bool(table),
                                   guide=self.cfg.guide)
        messages = [Message("system", prompt), Message("user", context)]
        self.print(
            f"turn {turn}: frame #{frame.seq} age {1000 * (request_t - obs_t):.0f} ms, "
            f"{frame.width}x{frame.height}, {len(frame.jpeg) // 1024} KB -> {self.provider.name}"
        )
        self._log("turn", turn=turn, frame_seq=frame.seq, frame_t=frame.t, request_t=request_t, context=context,
                  elements=len(table) if table else 0)

        parser = LineParser(width=frame.width, height=frame.height, space=self.space, elements=table if table else None)
        queue: asyncio.Queue = asyncio.Queue()
        n_cmds = 0
        watchers: list[asyncio.Task] = []

        async def dispatcher() -> None:
            while True:
                item = await queue.get()
                if item is None:
                    return
                cmd, timing, assessment = item
                if self._hold is not None:
                    await self._hold.wait()  # an overlapped step_done may still end the task
                await self._dispatch(cmd, timing, frame, assessment)
                if cmd.verb in MUTATING and timing.extra.get("verdict") != "deny":
                    self._turn_mutated = True
                if not self.cfg.dry_run and cmd.verb in MUTATING:
                    w = asyncio.create_task(self._watch_app_response(timing))
                    watchers.append(w)
                    self._watchers.append(w)

        assessments = []
        disp_task = asyncio.create_task(dispatcher())
        replan_task = None
        replan = self.cfg.replan_check if self.cfg.replan_check is not None else not self.cfg.dry_run
        if replan and not self.cfg.guide:
            replan_task = asyncio.create_task(self._replan_watch(request_t))
        stream = self.provider.stream(messages, images=images, max_tokens=self.cfg.max_tokens)
        line_start: float | None = None
        stopped = False
        text_parts: list[str] = []
        timing_obj = None

        done_queued = False

        def handle(parsed: list, now: float, ls: float | None) -> None:
            nonlocal n_cmds, done_queued
            pt = getattr(self.provider, "timing", None)
            headers_t = _mono_to_session(self.clock, getattr(pt, "headers_at", None))
            for p in parsed:
                if done_queued:
                    # `done` ends the turn: lines the model wrote after it never run.
                    self.print(f"ignored after done: {p.raw}")
                    self._log("after_done", turn=turn, raw=p.raw)
                    continue
                if isinstance(p, Rejected):
                    self.print(f"rejected: {p.raw!r} ({p.reason})")
                    self.feedback.append(f"rejected {p.raw!r}: {p.reason}")
                    self._log("rejected", raw=p.raw, reason=p.reason)
                    continue
                n_cmds += 1
                t = ActionTiming(
                    turn=turn,
                    index=n_cmds,
                    command=p.raw,
                    frame_t=obs_t,
                    request_t=request_t,
                    headers_t=headers_t,
                    line_start_t=ls if ls is not None else now,
                    line_done_t=now,
                )
                self.print(f"cmd {turn}.{n_cmds}  {p.raw}")
                context = f"Task: {self.task}\nRecent: {'; '.join(self.confirmed[-4:])}"
                assessment = asyncio.create_task(self.gate.assess(p, frame, context))
                assessments.append(assessment)
                queue.put_nowait((p, t, assessment))
                if p.verb == "done":
                    done_queued = True

        try:
            async for chunk in stream:
                now = self.clock.now()
                text_parts.append(chunk)
                if self.killswitch.stopped or self.interrupted.is_set():
                    stopped = True
                    break
                if line_start is None and chunk.strip():
                    line_start = now
                if "\n" in chunk:
                    parsed = parser.feed(chunk)
                    handle(parsed, now, line_start)
                    line_start = now if parser.buffer.strip() else None
                else:
                    parser.feed(chunk)
            else:
                handle(parser.flush(), self.clock.now(), line_start)
            queue.put_nowait(None)
            await disp_task
        except (asyncio.CancelledError, Exception) as exc:
            if isinstance(exc, Exception):
                self.print(f"provider error: {type(exc).__name__}: {str(exc)[:300]}")
                self._log("provider_error", error=str(exc)[:500])
            children = [disp_task, *assessments, *watchers]
            for child in children:
                child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            stopped = True  # close the model stream below
            raise
        finally:
            if replan_task:
                replan_task.cancel()
            aclose = getattr(stream, "aclose", None)
            if stopped and aclose:
                try:
                    await aclose()
                except Exception:
                    pass
        pt = getattr(self.provider, "timing", None)
        ttft = None
        if pt is not None and pt.first_token_at is not None:
            ttft = (pt.first_token_at - pt.request_start) * 1000
        self._log(
            "turn_done",
            turn=turn,
            commands=n_cmds,
            text="".join(text_parts),
            prose=parser.prose[-5:],
            ttft_ms=ttft,
            input_tokens=getattr(pt, "input_tokens", None),
            output_tokens=getattr(pt, "output_tokens", None),
        )
        if n_cmds == 0:
            if native_cua:
                self.feedback.append(
                    "Your last turn produced no tool calls or completion summary. Call the computer tool (or open_app/close_app) or reply with a short completion summary."
                )
            else:
                self.feedback.append("Your last reply had no valid command lines. Reply with commands only.")
            if parser.prose:
                self.print(f"model prose (ignored): {parser.prose[-1][:160]!r}")
        # App-response watchers keep running into the next turn: they only
        # fill in clocks, and the loop waits for the screen to react itself.
        return n_cmds, stopped

    async def _replan_watch(self, request_t: float) -> None:
        """Mid-stream stale-plan detection: an unexpected screen change (not
        right after our own action) triggers a `needs_replan` question."""
        checked_seq = 0
        base = self.ring.newest()  # what the planner was shown
        while True:
            await asyncio.sleep(0.1)
            f = self.ring.newest()
            if f is None or not f.changed or f.t <= request_t or f.seq <= checked_seq:
                continue
            if self._last_dispatch_t is not None and f.t - self._last_dispatch_t < 1.0:
                continue
            checked_seq = f.seq
            if self._small_change(f, base):
                continue  # a caret, a counter, the pointer: not a stale plan
            plan = "; ".join(self.confirmed[-6:]) or self.task
            answers = await self._decide([dq.needs_replan()], text=f"Task: {self.task}\nPlan so far: {plan}", images=[f])
            if answers and (answers[0].probability or 0) >= 0.6:
                self.print(f"needs_replan p={answers[0].probability:.2f}: stopping this turn")
                self.feedback.append("The screen changed unexpectedly; re-plan from the new screenshot.")
                self.interrupt("needs_replan")
                return

    def _small_change(self, f: Frame, base: Frame | None = None) -> bool:
        """True when the client says only a small region changed ([] = none).

        Never small when, compared with `base`, a window appeared or closed
        (the client's window count) or the captured area changed size: a
        dialog or sheet matters however few pixels it covers."""
        if base is not None and (
            f.meta.get("windows") != base.meta.get("windows") or (f.width, f.height) != (base.width, base.height)
        ):
            return False
        rect = f.meta.get("changed_rect")
        if not isinstance(rect, list):
            return False
        if not rect:
            return True
        if len(rect) != 4:
            return False
        return rect[2] * rect[3] < self.cfg.replan_min_area * f.width * f.height

    async def _settle(self) -> None:
        """Wait (bounded) until the screen shows a reaction to our last action.

        Uses a tighter settling bound for fast actions (click/press/type) while keeping
        the full `app_response_timeout_s` when launching an app (`open`). If a click or
        Return produced no visible screen change, tell the planner so it neither assumes
        success nor blindly repeats the same click.
        """
        if not self.cfg.dry_run and self._last_dispatch_t is not None:
            last_cmd = self._last_mutating_cmd
            before_frame = self._last_mutating_before_frame
            timeout = self.cfg.app_response_timeout_s
            if last_cmd is not None and last_cmd.verb != "open":
                timeout = min(timeout, 0.9)
            changed = await self.ring.wait_change_after(self._last_dispatch_t, timeout)
            selected_only_ver = None
            if (
                changed is not None
                and last_cmd is not None
                and last_cmd.verb == "click"
                and before_frame is not None
                and len(before_frame.jpeg) > 32
                and len(changed.jpeg) > 32
                and "x" in last_cmd.args
                and "y" in last_cmd.args
            ):
                from ..verify import verify_action_effect

                fg = changed.meta.get("fg_window") if isinstance(changed.meta, dict) else None
                app_name = (
                    (fg.get("app") if isinstance(fg, dict) else None)
                    or self.frontmost_app()
                    or ""
                )
                ver = verify_action_effect(
                    before_frame,
                    changed,
                    cmd_verb="click",
                    click_xy=(int(last_cmd.args["x"]), int(last_cmd.args["y"])),
                    app_name=str(app_name),
                    user_intent=self.task,
                )
                if ver.outcome == "selected_only" and ver.suggest_double_click:
                    selected_only_ver = ver

            if changed is not None and selected_only_ver is None:
                self._stale_action_streak = 0
            elif selected_only_ver is not None and last_cmd is not None:
                self._stale_action_streak += 1
                self.feedback.append(selected_only_ver.hint)
                self._log(
                    "verify_selected_only",
                    cmd=last_cmd.as_written,
                    local_diff=selected_only_ver.local_diff,
                    outer_diff=selected_only_ver.outer_diff,
                )
            elif last_cmd is not None:
                is_click = last_cmd.verb in ("click", "double", "el_press")
                is_return = last_cmd.verb == "press" and any(
                    k in ("return", "enter") for k in last_cmd.args.get("keys", ())
                )
                if is_click or is_return:
                    self._stale_action_streak += 1
                    limit = self.cfg.loop_guard_limit
                    if self._stale_action_streak == 2 and (limit <= 0 or limit > 2):
                        self._recoveries += 1
                        if last_cmd.verb == "click":
                            strategy = "尝试双击、系统控件或快捷键"
                            advice = (
                                f"SELF-RECOVERY (Strategy Switch): single click {last_cmd.as_written} caused no screen change twice. "
                                "Switch strategy NOW instead of single-clicking the same spot again: "
                                "(1) try DOUBLE-CLICK (`double X Y` / `double_click`) if this is a song row, desktop icon, or file/folder, OR "
                                "(2) trigger a numbered UIA control (#N) / explicit Play/Open button if available, OR "
                                "(3) use a keyboard shortcut / Tab / Enter / scroll first."
                            )
                        elif last_cmd.verb == "double":
                            strategy = "改用系统控件或快捷键"
                            advice = (
                                f"SELF-RECOVERY (Strategy Switch): {last_cmd.as_written} caused no screen change twice. "
                                "Switch strategy NOW instead of clicking the same spot again: "
                                "(1) trigger a numbered UIA control (#N) if available, OR "
                                "(2) use a keyboard shortcut / Tab / Enter / Alt menu, OR "
                                "(3) scroll first to bring the real button into view."
                            )
                        elif last_cmd.verb == "el_press":
                            strategy = "改用坐标点击或先激活窗口"
                            advice = (
                                f"SELF-RECOVERY (Strategy Switch): UIA press {last_cmd.as_written} had no visible effect twice. "
                                "Switch strategy NOW: try a direct coordinate click/double-click on the control center, "
                                "or focus the target window with open \"AppName\" first."
                            )
                        else:
                            strategy = "检查弹窗并点击确认按钮"
                            advice = (
                                f"SELF-RECOVERY (Strategy Switch): {last_cmd.as_written} caused no reaction twice. "
                                "Check if a dialog/popup or unfocused field is blocking, and explicitly click the submit/target button."
                            )
                        self.feedback.append(advice)
                        self._log("self_recovery", cmd=last_cmd.as_written, strategy=strategy)
                        self._emit_progress(
                            f"上一步无反应，正在自动换招重试（{strategy}）…",
                            status="recovering",
                            strategy=strategy,
                        )
                    else:
                        extra = (
                            " If this item is a song row (e.g. 网易云音乐), desktop icon, or file/folder, try DOUBLE-CLICK (`double X Y` / `double_click`) or click an explicit Play/Open button."
                            if last_cmd.verb == "click"
                            else ""
                        )
                        self.feedback.append(
                            f"Notice: {last_cmd.as_written} caused no visible screen change. "
                            f"Do NOT assume it succeeded or blindly repeat the same click; check focus, menus, or try another target.{extra}"
                        )
                    if limit > 0 and (self._stale_action_streak >= limit or self._same_spot_streak >= limit):
                        self._loop_guard_reason = (
                            f"连续 {max(self._stale_action_streak, self._same_spot_streak)} 次操作画面都没有变化"
                            "（已尝试自动换招仍无响应，可能按钮不可点或窗口未聚焦），已暂停防卡死，等你接手或换个指令再试。"
                        )
            self._last_mutating_cmd = None
            self._last_mutating_before_frame = None

    async def _app_state(self, frame: Frame) -> str:
        """Element names and values for a step_done question, so a decider
        can read the result label instead of only squinting at pixels."""
        if self.elements is None:
            return ""
        # Never wait here (a decision is on the critical path) and never use a
        # table read before this frame: its values could contradict the image.
        table = self.elements.for_frame(frame.width, frame.height)
        state = table.state_text() if table and table.frame_seq >= frame.seq else ""
        return f"\nApp state from accessibility (untrusted app text): {state}" if state else ""

    def frontmost_app(self) -> str | None:
        """The frontmost app's name, when the client reports it (None: unknown)."""
        return None

    def _app_check(self) -> str | None:
        """After `open "X"`: why the screen does not show X in front, or None.
        Unknown (no report, dry run) is None: step_done still judges the frame."""
        if self._opened is None or self.cfg.dry_run:
            return None
        front = self.frontmost_app()
        if not front or same_app(self._opened, front):
            return None
        return f'"{self._opened}" is not in front (the frontmost app is "{front}")'

    def _build_evidence_receipt(self, result: RunResult, turns: int) -> str:
        """Build a concise auditable completion receipt (NOCA Control #5)."""
        frame = self.ring.newest()
        acted_n = sum(
            1
            for t in self.timings
            if not t.extra.get("error")
            and t.extra.get("verdict") != "deny"
            and t.command.split(" ", 1)[0] in MUTATING
        )
        parts = [f"共 {max(1, turns)} 轮"]
        if acted_n:
            parts.append(f"执行 {acted_n} 步操作")
        if frame is not None:
            fg = frame.meta.get("fg_window") if isinstance(frame.meta, dict) else None
            app_lbl = (
                (fg.get("app") if isinstance(fg, dict) else None)
                or self.frontmost_app()
                or self._opened
                or ""
            )
            frame_part = f"已核对最新画面 #{frame.seq}"
            if app_lbl:
                frame_part += f"（{app_lbl}）"
            parts.append(frame_part)
        if result.verified_p is not None:
            parts.append(f"结果校验 {round(result.verified_p * 100)}%")
        reconciled_n = sum(1 for e in self._inflight_ledger if e.get("status") == "reconciled")
        if reconciled_n:
            parts.append(f"已核对 {reconciled_n} 项高危在途动作")
        return "验证回执：" + "，".join(parts) + "。"

    async def _early_done(self) -> float | None:
        """step_done about the whole task on the settled frame."""
        frame = self.ring.newest()
        if frame is None:
            return None
        if self._uncertain_actions():
            return 0.0
        if self._app_check():
            return 0.0
        answers = await self._decide(
            [dq.step_done()],
            text=f"Task: {self.task}\nExpected effect: everything the task asks for is complete."
            + await self._app_state(frame),
            images=[frame],
        )
        if not answers or answers[0].probability is None:
            return None
        self.print(f"early step_done p={answers[0].probability:.2f} ({answers[0].latency_ms:.0f} ms)")
        return answers[0].probability

    async def _verify_done(self, summary: str) -> float | None:
        await self._settle()  # the done turn may have acted: judge the frame that shows it
        uncertain = self._uncertain_actions()
        frame = self.ring.newest()
        if uncertain and not self.cfg.dry_run:
            # NOCA Control #3: never allow `done` while an irreversible action's effect
            # is still uncertain without observing a fresher post-error frame.
            if frame is None or any(frame.seq <= u["frame_seq"] and self._reconciled_seq <= u["frame_seq"] for u in uncertain):
                cmds = ", ".join(u["cmd"] for u in uncertain)
                why = f"irreversible action(s) still uncertain without a fresher screen check ({cmds})"
                self.print(f"done refused: {why}")
                self._log("done_check", ok=False, reason=why)
                self.feedback.append(
                    f"RECONCILIATION REQUIRED: You wrote done, but {why}. "
                    "Inspect the latest screenshot first to verify whether it already took effect, or report via say."
                )
                return 0.0
        if why := self._app_check():
            self.print(f"done refused: {why}")
            self._log("done_check", ok=False, reason=why)
            self.feedback.append(f"You wrote done, but {why}. Check the screen and continue, or say what went wrong.")
            return 0.0
        if frame is None:
            return None
        answers = await self._decide(
            [dq.step_done()], text=f"Task: {self.task}\nExpected effect: {summary}" + await self._app_state(frame),
            images=[frame],
        )
        if not answers or answers[0].probability is None:
            return None
        p = answers[0].probability
        self.print(f"step_done p={p:.2f} ({answers[0].backend}, {answers[0].latency_ms:.0f} ms)")
        if uncertain and p >= self.cfg.done_threshold:
            for u in uncertain:
                u["status"] = "reconciled"
                u["reconciled_frame_seq"] = frame.seq
        return p

    # -------------------------------------------------------------------- run
    async def run(self, task: str) -> RunResult:
        """Run a task. Held keys and buttons are released however it ends,
        including a cancel (user stop, session closed) or an unexpected error."""
        try:
            return await self._run(task)
        except BaseException:
            for w in self._watchers:
                w.cancel()
            self._watchers = []
            released = self.executor.release_all()
            if released:
                self.print(f"released held input: {' '.join(e.describe() for e in released)}")
            raise

    async def _run(self, task: str) -> RunResult:
        self.task = task
        start = self.clock.now()
        if self.tasks.active() is None:
            self.tasks.add(task, activate=True)
        first = await self.ring.wait_first(timeout=5.0)
        if first is None:
            return RunResult("error", error="no frames captured (Screen Recording permission?)")
        if self.transcript:
            await self.ground_target(self.transcript[-1], first)
        else:
            await self.ground_target(task, first)
        result = RunResult("max_turns")
        turn = 0
        while turn < self.cfg.max_turns:
            if self.killswitch.stopped:
                result.status = "stopped"
                result.summary = self.killswitch.reason or "stopped"
                break
            if self.clock.now() - start > self.cfg.max_seconds:
                result.status = "timeout"
                break
            if self.interrupted.is_set():
                reason = self._interrupt_reason
                self._interrupt_reason = ""
                released = self.executor.release_all()
                if released:
                    self.print(f"released held input: {' '.join(e.describe() for e in released)}")
                self.interrupted.clear()
                if reason == "user_steer":
                    self._emit_progress("收到实时插话，正在按新指令调整…", status="running")
                elif reason in ("stale_target", "command_error", "needs_replan"):
                    self.feedback.append("The screen or command state changed; re-check the latest screenshot and continue.")
                else:
                    self.print("interrupted: waiting for the user to be idle for 1.5 s")
                    while self.user_idle and self.user_idle() < 1.5 and not self.killswitch.stopped:
                        await asyncio.sleep(0.1)
                    self.feedback.append("The user interrupted; re-check the screen before acting.")
            turn += 1
            early = None
            if (
                self._turn_mutated
                and self.cfg.early_done_threshold is not None
                and self.decider is not None
                and not self.cfg.dry_run
            ):
                # Overlap: the planner starts on the same frame while step_done
                # judges it; the planner's commands wait for the answer.
                self._hold = asyncio.Event()
                early = asyncio.create_task(self._early_done())
            self._current_turn = turn
            self._emit_progress(
                f"第 {turn} 步：正在观察屏幕并规划操作…" if turn == 1 else f"第 {turn} 步：检查结果并继续执行…",
                step=turn,
                status="running",
            )
            self._turn_mutated = False
            self._inspected = self._showed = self._refused_turn = False
            turn_task = asyncio.create_task(self._turn(turn))
            if early is not None:
                try:
                    p = await early
                except BaseException:
                    turn_task.cancel()
                    await asyncio.gather(turn_task, return_exceptions=True)
                    raise
                if p is not None and p >= self.cfg.early_done_threshold:
                    turn_task.cancel()
                    await asyncio.gather(turn_task, return_exceptions=True)
                    self._hold = None
                    self._log("early_done", turn=turn, p=p)
                    result.status, result.verified_p = "done", p
                    result.summary = f"verified complete by step_done (p={p:.2f}) without another planner turn"
                    turn -= 1  # that planner turn was abandoned before it acted
                    break
                self._hold.set()
                self._hold = None
            try:
                n, stopped = await turn_task
            except Exception as exc:
                result.status, result.error = "error", f"{type(exc).__name__}: {str(exc)[:300]}"
                break
            result.commands += n
            if stopped and self.killswitch.stopped:
                result.status, result.summary = "stopped", self.killswitch.reason or "stopped"
                break
            if self.interrupted.is_set() and self._interrupt_reason == "user_steer":
                self._done_summary = None
                continue
            if self.cfg.guide and self._showed and (self._done_summary is not None or not self._inspected):
                # Answered (or nothing more to look at): the user acts next.
                # Nothing changed on screen, so there is nothing to verify.
                # A turn whose lines were all refused gets another turn, with
                # the refusals as feedback.
                result.status = "done"
                result.summary = self._done_summary or " ".join(self.said[-2:]) or "answered"
                break
            if self._done_summary is not None:
                summary = self._done_summary
                # Even when verify_done is off, still enforce NOCA Control #3 reconciliation gate.
                if not self.cfg.verify_done and not self.cfg.dry_run and self._uncertain_actions():
                    latest = self.ring.newest()
                    if latest is None or any(
                        latest.seq <= u["frame_seq"] and self._reconciled_seq <= u["frame_seq"]
                        for u in self._uncertain_actions()
                    ):
                        if turn < self.cfg.max_turns:
                            self.feedback.append(
                                "RECONCILIATION REQUIRED: An irreversible action had an uncertain outcome. "
                                "Inspect a newer frame before declaring done."
                            )
                            self._done_summary = None
                            continue
                        result.status, result.summary = "unverified", summary
                        result.error = "irreversible action still uncertain without fresher screen verification"
                        break
                    for u in self._uncertain_actions():
                        u["status"] = "reconciled"
                        u["reconciled_frame_seq"] = latest.seq
                p = await self._verify_done(summary) if self.cfg.verify_done else None
                result.verified_p = p
                if self.cfg.verify_done and not self.cfg.dry_run and p is None:
                    # The action may have succeeded. A missing verdict is no reason to repeat it.
                    result.status, result.summary = "unverified", summary
                    result.error = "model said done but step_done returned no verdict"
                    break
                if p is not None and p < self.cfg.done_threshold:
                    if not self.cfg.dry_run and turn < self.cfg.max_turns:
                        self.print(f"not done yet: step_done p={p:.2f} < {self.cfg.done_threshold}, continuing")
                        self.feedback.append(
                            f"Verifier thinks the task is not done yet (p={p:.2f}). Check the screen and continue."
                        )
                        self._done_summary = None
                        continue
                    why = "dry-run: the screen never changes" if self.cfg.dry_run else "no turns left"
                    result.status = "unverified"
                    result.summary = summary
                    result.error = (
                        f"model said done but step_done p={p:.2f} < {self.cfg.done_threshold} "
                        f"(the latest screenshot does not show the claimed effect; {why})"
                    )
                    break
                result.status, result.summary = "done", summary
                break
            # Let the screen react before the next observation.
            if not self.interrupted.is_set():
                await self._settle()
            if self._loop_guard_reason:
                self.print(f"loop_guard: {self._loop_guard_reason}")
                self._log(
                    "loop_guard",
                    reason=self._loop_guard_reason,
                    stale_streak=self._stale_action_streak,
                    same_spot_streak=self._same_spot_streak,
                )
                result.status = "stopped"
                result.summary = self._loop_guard_reason
                break
            self._maybe_checkpoint(turn)
        result.turns = turn
        if result.status == "done":
            result.evidence_receipt = self._build_evidence_receipt(result, turn)
            if self.checkpoint_store is not None and self.checkpoint_key:
                try:
                    self.checkpoint_store.clear_checkpoint(self.checkpoint_key)
                except Exception:
                    pass
        elif self.confirmed and self.checkpoint_store is not None and self.checkpoint_key:
            self._maybe_checkpoint(turn, status="paused", force=True)
        # Clocks still waiting for a screen change are not worth waiting for.
        for w in self._watchers:
            w.cancel()
        await asyncio.gather(*self._watchers, return_exceptions=True)
        self._watchers = []
        released = self.executor.release_all()
        if released:
            self.print(f"released held input: {' '.join(e.describe() for e in released)}")
        result.timings = self.timings
        for t in self.timings:
            self._log("timing", **t.to_dict())
        self._log(
            "run_done",
            status=result.status,
            summary=result.summary,
            evidence_receipt=result.evidence_receipt,
            turns=turn,
            commands=result.commands,
            error=result.error,
        )
        return result


def timing_table(timings: list[ActionTiming]) -> str:
    cols = ["observation", "transport", "inference", "line", "dispatch", "app_response", "feedback", "total"]
    short = ["obs", "net", "inf", "line", "disp", "app", "fb", "total"]
    head = f"{'#':>5}  {'command':<34}" + "".join(f"{s:>7}" for s in short)
    rows = [head, "-" * len(head)]
    for t in timings:
        c = t.clocks()
        cells = "".join(f"{'-' if c[k] is None else f'{c[k]:.0f}':>7}" for k in cols)
        cmd = t.command if len(t.command) <= 34 else t.command[:31] + "..."
        rows.append(f"{t.turn}.{t.index:<3}  {cmd:<34}{cells}")
    return "\n".join(rows)

"""Offline unit & integration tests for VoxPilot v0.3.30 — Skydive 5-Pillar Engineering Parity."""
from __future__ import annotations

import asyncio
import ctypes
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from freefall.act.events import HeldState, OSEvent, plan_events
from freefall.act.mapping import Mapping
from freefall.act.win32 import Win32Backend, is_point_in_self_window
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.checkpoint import TaskCheckpointStore, sanitize_checkpoint_text
from freefall.clock import SessionClock
from freefall.commands import Command, LineParser, Rejected, parse_line
from freefall.config import Config
from freefall.providers.base import Provider
from freefall.safety.gate import SafetyGate
from freefall.server.dispatch import WireSink, target
from freefall.server.session import Session
from freefall.types import DisplayGeometry, Frame


# ---------------------------------------------------------------------------
# Pillar 1: Pointer ACK + Mid-Typing Focus Circuit Breaker + Self-Window Guard
# ---------------------------------------------------------------------------

class _MockUser32:
    def __init__(self, *, cursor_pos=(0, 0), fg_sequence=None):
        self.cursor_pos = cursor_pos
        self.fg_sequence = list(fg_sequence or [1001])
        self.fg_idx = 0
        self.sent_count = 0

    def GetSystemMetrics(self, idx: int) -> int:
        return {76: 0, 77: 0, 78: 1920, 79: 1080}.get(idx, 0)

    def SendInput(self, n: int, arr, size: int) -> int:
        self.sent_count += n
        return n

    def MapVirtualKeyW(self, vk: int, map_type: int) -> int:
        return vk & 0xFF

    def GetCursorPos(self, pt_ptr) -> int:
        pt = pt_ptr._obj
        pt.x = int(self.cursor_pos[0])
        pt.y = int(self.cursor_pos[1])
        return 1

    def GetForegroundWindow(self) -> int:
        val = self.fg_sequence[min(self.fg_idx, len(self.fg_sequence) - 1)]
        self.fg_idx += 1
        return val

    def GetWindowTextLengthW(self, hwnd: int) -> int:
        return 0

    def GetWindowTextW(self, hwnd: int, buf, cap: int) -> int:
        return 0


def test_pillar1_pointer_ack_detects_unacknowledged_move():
    # Mock cursor stays stuck at (10, 10) while SendInput tries to move to (500, 400).
    u32 = _MockUser32(cursor_pos=(10, 10))
    backend = Win32Backend(user32=u32, verify_delivery=True)
    with pytest.raises(OSError, match="Windows did not acknowledge pointer movement"):
        backend.post(OSEvent("mouse_move", x=500.0, y=400.0))


def test_pillar1_pointer_ack_succeeds_when_cursor_arrives():
    u32 = _MockUser32(cursor_pos=(501, 399))
    backend = Win32Backend(user32=u32, verify_delivery=True)
    backend.post(OSEvent("mouse_move", x=500.0, y=400.0))
    assert u32.sent_count >= 1


def test_pillar1_mid_typing_focus_change_circuit_breaker():
    # Foreground HWND changes mid-string (1001 -> 1001 -> 2002) while typing "hello".
    u32 = _MockUser32(fg_sequence=[1001, 1001, 2002, 2002])
    backend = Win32Backend(user32=u32, verify_delivery=True, char_delay_s=0.0)
    with pytest.raises(OSError, match="Keyboard focus changed during input"):
        backend.post(OSEvent("unicode", text="hello"))


def test_pillar1_self_window_point_check():
    rects = [(400, 10, 920, 74)]
    assert is_point_in_self_window(600, 40, rects=rects) is True
    assert is_point_in_self_window(200, 300, rects=rects) is False


def test_pillar1_wiresink_blocks_click_inside_self_window(tmp_path):
    async def _run():
        from freefall.act.quartz import DryRunBackend

        cfg = Config(data_dir=tmp_path, provider="fake:demo", decider="local")
        s = Session(cfg, ws=_CaptureWS(), host_exec=True)
        s.modes = {"dry-run", "drive"}
        s.consent = True
        s.mode = "drive"
        s.cmd_id = "0001"
        disp = DisplayGeometry(0, 0.0, 0.0, 1280.0, 720.0, 1.0)
        frame = Frame(b"jpg", 1280, 720, 1.0, display=disp)
        s.ring.push(frame, seq=1)
        cmd = parse_line("click 640 40", width=1280, height=720)
        assert isinstance(cmd, Command)
        with (
            patch("freefall.server.dispatch.make_input_backend", return_value=DryRunBackend()),
            patch("sys.platform", "win32"),
            patch("freefall.act.win32.is_foreground_elevated", return_value=(False, "")),
            patch("freefall.act.win32.is_point_in_self_window", return_value=True),
        ):
            sink = WireSink(s)
            res = await sink.execute(cmd, frame)
        assert res.error is not None
        assert "self_window_blocked" in res.error

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Pillar 2: Live Voice Auto-Reconnect + Esc Cancel + Pending Text Queue
# ---------------------------------------------------------------------------

class _FakeLiveBackend:
    name = "fake-live:test"
    max_fps = 1.0

    def __init__(self) -> None:
        self.sent_texts: list[str] = []
        self.closed = False

    async def send_text(self, text: str) -> None:
        self.sent_texts.append(text)

    async def close(self) -> None:
        self.closed = True


class _FakeLiveAgent:
    def __init__(self, backend: _FakeLiveBackend) -> None:
        self.backend = backend

    def cancel_tools(self):
        return []

    async def close(self) -> None:
        await self.backend.close()


class _CaptureWS:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def send(self, payload):
        if isinstance(payload, str):
            self.events.append(json.loads(payload))


def test_pillar2_live_auto_reconnect_and_pending_text_flush(tmp_path):
    async def _run():
        ws = _CaptureWS()
        cfg = Config(data_dir=tmp_path, provider="fake:demo", decider="local")
        s = Session(cfg, ws=ws, host_exec=True)
        s.LIVE_RECONNECT_DELAYS = (0.02, 0.02)

        old_backend = _FakeLiveBackend()
        s.live = _FakeLiveAgent(old_backend)
        s._live_reconnect_provider = "fake-live:test"

        reconnected_backend = _FakeLiveBackend()
        attempts = 0

        async def _fake_live_start(provider=None, *, _from_reconnect: bool = False):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ValueError("transient network drop")
            s.live = _FakeLiveAgent(reconnected_backend)
            await s.emit("live.state", on=True, provider="fake-live:test")
            if s._live_pending_texts:
                queued = list(s._live_pending_texts)
                s._live_pending_texts.clear()
                for q in queued:
                    await reconnected_backend.send_text(q)

        s.live_start = _fake_live_start  # type: ignore[method-assign]

        await s.live_stop(disconnected=True)
        # While reconnecting, queue a user text command.
        await asyncio.sleep(0.005)
        assert s._live_reconnect_task is not None
        await s.receive(json.dumps({"type": "input.text.append", "data": {"text": "帮我打开计算器"}}))
        assert "帮我打开计算器" in s._live_pending_texts or "帮我打开计算器" in reconnected_backend.sent_texts

        # Wait for second retry to succeed and flush queued text.
        await asyncio.sleep(0.12)
        assert attempts == 2
        assert s.live is not None
        assert reconnected_backend.sent_texts == ["帮我打开计算器"]
        reconnecting_events = [
            e for e in ws.events if e["type"] == "live.state" and e["data"].get("reconnecting") is True
        ]
        assert len(reconnecting_events) >= 1
        await s.close()

    asyncio.run(_run())


def test_pillar2_esc_cancels_live_reconnect(tmp_path):
    async def _run():
        ws = _CaptureWS()
        cfg = Config(data_dir=tmp_path, provider="fake:demo", decider="local")
        s = Session(cfg, ws=ws, host_exec=True)
        s.LIVE_RECONNECT_DELAYS = (5.0,)
        s.live = _FakeLiveAgent(_FakeLiveBackend())
        s._live_reconnect_provider = "fake-live:test"

        await s.live_stop(disconnected=True)
        await asyncio.sleep(0.01)
        assert s._live_reconnect_task is not None and not s._live_reconnect_task.done()

        # Esc (computer.input.nack scope=escape) cancels reconnect cleanly.
        await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape"}}))
        await asyncio.sleep(0.01)
        assert s._live_reconnect_task is None
        await s.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Pillar 3: Reserved Launcher Hotkey Guard
# ---------------------------------------------------------------------------

def test_pillar3_safety_gate_denies_reserved_launcher_shortcuts():
    gate = SafetyGate(live=True)
    for combo in ("press control+d", "press ctrl+d", "press ctrl+shift+space"):
        cmd = parse_line(combo)
        assert isinstance(cmd, Command)
        with patch("freefall.safety.gate.sys.platform", "win32"):
            v = gate.rule_check(cmd)
        assert v is not None
        assert v.action == "deny"
        assert "launcher" in v.reason.lower() or "reserved" in v.reason.lower()


# ---------------------------------------------------------------------------
# Pillar 4: TaskCheckpointStore + Automatic Context Compaction & Handoff
# ---------------------------------------------------------------------------

def test_pillar4_checkpoint_store_roundtrip_and_secret_redaction(tmp_path):
    store = TaskCheckpointStore.in_data_dir(tmp_path)
    cp = store.save_checkpoint(
        "s1_task_7",
        goal="登录并整理报表",
        turn=8,
        completed_steps=[
            'open "Chrome" (ok)',
            'type "super-secret-password-999" (ok)',
            "click 400 300 (ok)",
        ],
        findings=["api_key=sk-1234567890abcdef1234567890abcdef", "已打开报表页"],
        next_steps="导出本月 CSV",
        notes={"report_month": "2026-12", "password": "password=MySecretPass123"},
        status="paused",
    )
    assert cp.turn == 8
    raw_disk = (tmp_path / "task-checkpoints.json").read_text(encoding="utf-8")
    assert "super-secret-password-999" not in raw_disk
    assert "sk-1234567890abcdef" not in raw_disk
    assert "MySecretPass123" not in raw_disk
    assert "<text>" in raw_disk

    reloaded = TaskCheckpointStore.in_data_dir(tmp_path)
    handoff = reloaded.format_handoff_context("s1_task_7")
    assert "Task Checkpoint Handoff" in handoff
    assert "已打开报表页" in handoff
    assert "report_month=2026-12" in handoff
    assert "导出本月 CSV" in handoff

    assert reloaded.clear_checkpoint("s1_task_7") is True
    assert reloaded.get_checkpoint("s1_task_7") is None


class _MultiTurnProvider(Provider):
    name = "fake:multi"

    def __init__(self, turns: list[str]) -> None:
        self._turns = list(turns)
        self.idx = 0

    async def stream(self, messages, *, images=(), max_tokens=600):
        line = self._turns[min(self.idx, len(self._turns) - 1)]
        self.idx += 1
        yield line


class _NoopSink:
    def __init__(self) -> None:
        from freefall.safety.killswitch import KillSwitch

        self.held = HeldState()
        self.killswitch = KillSwitch()

    async def execute(self, cmd: Command, frame: Frame | None):
        from freefall.act.executor import ExecResult

        return ExecResult(cmd, posted_t=1.0)

    def release_all(self):
        return []


def test_pillar4_brain_compacts_history_and_persists_checkpoint(tmp_path):
    async def _run():
        store = TaskCheckpointStore.in_data_dir(tmp_path)
        ring = FrameRing(4)
        ring.push(Frame(b"jpg", 1280, 720, 1.0, changed=True), seq=1)
        # 5 turns of 2 commands each = 10 confirmed commands; trigger compaction > 6 and periodic every 4 turns.
        provider = _MultiTurnProvider([
            'move 100 100\nwait 10\n',
            'move 120 120\nwait 10\n',
            'move 140 140\nwait 10\n',
            'move 160 160\nwait 10\n',
            'move 180 180\nwait 10\n',
        ])
        brain = Brain(
            provider=provider,
            decider=None,
            ring=ring,
            executor=_NoopSink(),
            gate=SafetyGate(live=False),
            clock=SessionClock(),
            checkpoint_store=store,
            checkpoint_key="task_long_1",
            printer=lambda _: None,
            config=BrainConfig(
                dry_run=True,
                max_turns=5,
                verify_done=False,
                checkpoint_every_turns=4,
                compact_confirmed_after=6,
            ),
        )
        res = await brain.run("完成长流程整理任务")
        assert res.status == "max_turns"
        # Confirmed list was compacted with a checkpoint summary header instead of growing unbounded.
        assert any(line.startswith("[checkpoint turn ") for line in brain.confirmed)
        assert len(brain.confirmed) <= 9
        # Checkpoint persisted on disk because task hit max_turns (paused for resume).
        cp = store.get_checkpoint("task_long_1")
        assert cp is not None
        assert cp.status == "paused"
        assert cp.turn == 5

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Pillar 5: Relative Coordinate Offsets (+X,-Y) & Multi-Waypoint Smooth Drag
# ---------------------------------------------------------------------------

def test_pillar5_relative_offsets_parse_and_plan_events():
    # Signed relative pair parses with rel=True; unsigned negative stays rejected.
    c_move = parse_line("move +15 -8", width=1280, height=720)
    assert isinstance(c_move, Command)
    assert c_move.args == {"x": 15, "y": -8, "rel": True}

    c_click = parse_line("click -10 +20 right", width=1280, height=720)
    assert isinstance(c_click, Command)
    assert c_click.args == {"x": -10, "y": 20, "button": "right", "count": 1, "rel": True}

    assert isinstance(parse_line("click -5 10", width=1280, height=720), Rejected)

    # target() ignores relative offsets so stale-patch diff never crops negative coords.
    frame = Frame(b"jpg", 1280, 720, 1.0)
    assert target(c_move, frame) is None

    # plan_events resolves relative offsets against HeldState.last_pointer and clamps to bounds.
    mapping = Mapping(shot_w=1280, shot_h=720, origin_x=0.0, origin_y=0.0, width_pt=1280.0, height_pt=720.0)
    held = HeldState()

    abs_move = parse_line("move 100 200", width=1280, height=720)
    assert isinstance(abs_move, Command)
    evs1 = plan_events(abs_move, mapping, held)
    assert evs1[0].x == 100.5 and evs1[0].y == 200.5

    evs2 = plan_events(c_move, mapping, held)
    assert evs2[0].x == 115.5 and evs2[0].y == 192.5
    assert held.last_pointer == (115.5, 192.5)

    # Clamps cleanly to display bounds on huge negative nudge.
    huge_neg = parse_line("move -999 -999", width=1280, height=720)
    assert isinstance(huge_neg, Command)
    evs3 = plan_events(huge_neg, mapping, held)
    assert evs3[0].x == 0.0 and evs3[0].y == 0.0


def test_pillar5_multi_waypoint_drag_interpolation():
    c_drag = parse_line("drag 100 100 200 150 300 100", width=1280, height=720)
    assert isinstance(c_drag, Command)
    assert c_drag.args["waypoints"] == [(100, 100), (200, 150), (300, 100)]
    assert (c_drag.args["x1"], c_drag.args["y1"]) == (100, 100)
    assert (c_drag.args["x2"], c_drag.args["y2"]) == (300, 100)

    # Norm1000 scaling converts all waypoints too.
    lp = LineParser(width=1000, height=500, space="norm1000")
    scaled = lp.feed("drag 100 200 500 600 900 200\n")[0]
    assert isinstance(scaled, Command)
    assert scaled.args["waypoints"] == [(100, 100), (500, 300), (900, 100)]

    mapping = Mapping(shot_w=1280, shot_h=720, origin_x=0.0, origin_y=0.0, width_pt=1280.0, height_pt=720.0)
    held = HeldState()
    evs = plan_events(c_drag, mapping, held)
    drag_evs = [e for e in evs if e.kind == "mouse_drag"]
    # 2 segments * 6 steps per segment = 12 smooth drag events, passing through midpoint (200.5, 150.5)
    assert len(drag_evs) == 12
    assert any(abs(e.x - 200.5) < 0.1 and abs(e.y - 150.5) < 0.1 for e in drag_evs)
    assert evs[-1].kind == "mouse_up" and evs[-1].x == 300.5 and evs[-1].y == 100.5
    assert held.last_pointer == (300.5, 100.5)

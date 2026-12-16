"""Offline unit tests for VoxPilot v0.3.14 security hardening (ported from freefall@2c67a77)."""
from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest

from freefall.act.backend import DryRunBackend
from freefall.act.executor import Executor
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.live.agent import ACT_LINE_LIMIT, LiveAgent
from freefall.safety.gate import SafetyGate, windows_deny


@pytest.mark.parametrize(
    "cmd_text",
    [
        "Start-Process cmd -ArgumentList '/c del C:\\temp\\a.txt'",
        "saps powershell @('-c', 'Remove-Item x')",
        "powershell -ExecutionPolicy Bypass -ec JABhAD0AMQA=",
        "pwsh -w hidden -e JABhAD0AMQA=",
        "powershell –EncodedCommand JABhAD0AMQA=",
        "Set-MpPreference -DisableRealtimeMonitoring $true",
        "Set-MpPreference -drtm $true",
        "Add-MpPreference -ExclusionPath C:\\Users\\Public",
    ],
)
def test_windows_deny_blocks_start_process_encoded_ps_and_defender_tampering(cmd_text: str):
    assert windows_deny(cmd_text), f"Expected windows_deny to block: {cmd_text!r}"


@pytest.mark.parametrize(
    "benign",
    [
        "powershell -File build.ps1 -e prod",
        "please start the meeting notes",
        "format this paragraph nicely",
    ],
)
def test_windows_deny_allows_benign_text(benign: str):
    assert not windows_deny(benign), f"Did not expect windows_deny to block: {benign!r}"


def test_gate_denies_session_chords_and_typing_while_modifier_held(monkeypatch):
    gate = SafetyGate()

    # macOS lock / logout / Force Quit chords are always denied
    for chord in ("press control+cmd+q", "press cmd+shift+q", "press cmd+option+escape"):
        v = gate.rule_check(parse_line(chord))
        assert v is not None and v.action == "deny", f"Expected deny for {chord}"

    # Windows Win+L and Ctrl+Alt+Del denied on win32
    monkeypatch.setattr(sys, "platform", "win32")
    for chord in ("press win+l", "press ctrl+alt+delete"):
        v = gate.rule_check(parse_line(chord))
        assert v is not None and v.action == "deny", f"Expected win32 deny for {chord}"

    # Typing while control or cmd is held is denied
    gate.held.add("control")
    v_type = gate.rule_check(parse_line('type "a"'))
    assert v_type is not None and v_type.action == "deny"
    gate.held.clear()
    assert gate.rule_check(parse_line('type "hello"')) is None


def test_executor_refuses_typing_while_control_or_cmd_held():
    ex = Executor(DryRunBackend(), SessionClock(), live=False)
    ex.held.keys.append("control")
    res = asyncio.run(ex.execute(parse_line('type "w"'), None))
    assert res.error is not None
    assert "control or cmd" in res.error


def test_live_agent_act_batch_limit_and_queued_after_deny():
    class _FakeSession:
        def __init__(self) -> None:
            self.clock = SessionClock()
            self.ring = SimpleNamespace(newest=lambda: None)
            self.calls: list[list[str]] = []

        async def live_act(self, lines: list[str]) -> list[str]:
            self.calls.append(list(lines))
            await asyncio.sleep(0.05)
            return ["denied: blocked by safety gate"]

    fake_s = _FakeSession()
    agent = LiveAgent(fake_s, backend=None, resolver=None, decider=None)

    # 1. Oversized batch (> ACT_LINE_LIMIT) is rejected up front without calling live_act
    too_many = ["wait 100"] * (ACT_LINE_LIMIT + 1)
    res_over = asyncio.run(agent.tool_act(too_many))
    assert res_over["ok"] is False
    assert str(ACT_LINE_LIMIT) in res_over["error"]
    assert fake_s.calls == []

    # 2. A queued act behind a denied act aborts without executing
    async def _run_concurrent():
        t1 = asyncio.create_task(agent.tool_act(["wait 100"]))
        await asyncio.sleep(0.01)
        t2 = asyncio.create_task(agent.tool_act(["wait 100"]))
        return await asyncio.gather(t1, t2)

    r1, r2 = asyncio.run(_run_concurrent())
    assert r1["ok"] is False and "denied" in r1["error"]
    assert r2["ok"] is False and "earlier action was denied" in r2["error"]
    assert len(fake_s.calls) == 1

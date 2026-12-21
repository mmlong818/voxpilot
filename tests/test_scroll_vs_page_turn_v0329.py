"""Offline regression tests for v0.3.29 Scroll vs Page-Turn Rule & Windows 1:1 Wheel Calibration.

Verifies:
1. Clear separation of intents:
   - "向下翻页" / "往下翻页" / "下一页" / "向上翻页" / "上一页" / "向下翻2页" -> PageDown / PageUp (full page)
   - "向下滚动" / "向下翻" / "往下滑" / "在PDF里向下翻" -> smooth mouse-wheel scroll (3 notches, never skips half a page!)
   - "向下滚一点" / "向下滚1格" / "往下滚一次" -> 1 exact physical mouse-wheel notch (WHEEL_DELTA = 120)!
2. End-to-end calibration from instant -> plan_events -> Win32Backend.post:
   - 1 wheel notch ("向下滚1格", dy=120px) -> events dy=-3 lines -> Windows mouseData == -120 (EXACTLY 1 physical wheel click!)
   - 3 wheel notches ("向下滚动", dy=360px) -> events dy=-9 lines -> Windows total mouseData == -360 (EXACTLY 3 wheel clicks, NOT 9!)
3. LIVE_PROMPT and Planner Windows prompt explicitly enforce the Scroll vs Page-Turn rule.
"""
from __future__ import annotations

import ctypes
from types import SimpleNamespace

import pytest

from freefall import instant
from freefall.act import win32
from freefall.act.events import HeldState, plan_events
from freefall.act.mapping import Mapping
from freefall.brain import prompt as brain_prompt
from freefall.commands import parse_line
from freefall.live.agent import LIVE_PROMPT


def _signed32(val: int) -> int:
    return ctypes.c_int32(val).value


@pytest.mark.parametrize(
    ("phrase", "expected_lines"),
    [
        ("向下翻页", ["press pagedown"]),
        ("往下翻页", ["press pagedown"]),
        ("在PDF里向下翻页", ["press pagedown"]),
        ("下一页", ["press pagedown"]),
        ("翻下一页", ["press pagedown"]),
        ("向下翻一页", ["press pagedown"]),
        ("向下翻2页", ["press pagedown", "press pagedown"]),
        ("往下翻两页", ["press pagedown", "press pagedown"]),
        ("向上翻页", ["press pageup"]),
        ("往上翻页", ["press pageup"]),
        ("上一页", ["press pageup"]),
        ("翻上一页", ["press pageup"]),
        ("向上翻2页", ["press pageup", "press pageup"]),
        ("page down", ["press pagedown"]),
        ("next page", ["press pagedown"]),
        ("page up", ["press pageup"]),
        ("previous page", ["press pageup"]),
    ],
)
def test_explicit_page_turn_uses_pagedown_pageup(phrase: str, expected_lines: list[str]) -> None:
    intent = instant.match(phrase)
    assert intent is not None, f"failed to match page turn {phrase!r}"
    lines = instant.plan(intent, 1280, 720)
    assert lines == expected_lines


@pytest.mark.parametrize(
    ("phrase", "expected_dy"),
    [
        ("向下滚动", 360),
        ("向下翻", 360),
        ("在PDF里向下翻", 360),
        ("在文档里向下滚动", 360),
        ("向下滚一格", 120),
        ("向下滚1格", 120),
        ("向下滚一次", 120),
        ("向下滚一点", 120),
        ("往下滑一点", 120),
        ("向上滚一格", -120),
        ("往下滚2格", 240),
    ],
)
def test_wheel_scroll_never_jumps_full_page(phrase: str, expected_dy: int) -> None:
    intent = instant.match(phrase)
    assert intent is not None, f"failed to match scroll {phrase!r}"
    assert intent.kind == "scroll"
    assert intent.dy == expected_dy


def test_windows_wheel_delta_calibration_1_to_1_notches(monkeypatch) -> None:
    """1 notch (120px) MUST emit exactly -120 (1 * WHEEL_DELTA), and 3 notches (360px) exactly -360 total."""
    sent: list[list[win32.INPUT]] = []

    class _FakeUser32:
        def GetSystemMetrics(self, idx: int) -> int:
            return {76: 0, 77: 0, 78: 1920, 79: 1080}[idx]

        def SendInput(self, n: int, arr, _sz: int) -> int:
            sent.append([arr[i] for i in range(n)])
            return n

    monkeypatch.setattr(win32, "ensure_dpi_aware", lambda: False)
    be = win32.Win32Backend(user32=_FakeUser32(), char_delay_s=0.001)
    monkeypatch.setattr(win32.time, "sleep", lambda _: None)

    mapping = Mapping(1280, 720, 0.0, 0.0, 1920.0, 1080.0, 1)

    # Case 1: "向下滚一格" -> 120px -> -3 lines -> EXACTLY 1 physical Windows wheel notch (-120)
    cmd1 = parse_line(instant.plan(instant.match("向下滚一格"), 1280, 720)[0], width=1280, height=720)
    evs1 = plan_events(cmd1, mapping, HeldState())
    sent.clear()
    for ev in evs1:
        be.post(ev)
    wheel_deltas_1 = [
        _signed32(inp.mi.mouseData)
        for batch in sent
        for inp in batch
        if inp.mi.dwFlags == win32.MOUSEEVENTF_WHEEL
    ]
    assert sum(wheel_deltas_1) == -120

    # Case 2: "向下滚动" -> 360px -> -9 lines -> EXACTLY 3 physical Windows wheel notches (-360 total, NOT -1080!)
    cmd3 = parse_line(instant.plan(instant.match("向下滚动"), 1280, 720)[0], width=1280, height=720)
    evs3 = plan_events(cmd3, mapping, HeldState())
    sent.clear()
    for ev in evs3:
        be.post(ev)
    wheel_deltas_3 = [
        _signed32(inp.mi.mouseData)
        for batch in sent
        for inp in batch
        if inp.mi.dwFlags == win32.MOUSEEVENTF_WHEEL
    ]
    assert wheel_deltas_3 == [-120, -120, -120]
    assert sum(wheel_deltas_3) == -360


def test_prompts_enforce_scroll_vs_page_turn_rule(monkeypatch) -> None:
    assert "SCROLL vs PAGE-TURN RULE" in LIVE_PROMPT
    assert "NEVER emit `press pagedown`" in LIVE_PROMPT

    monkeypatch.setattr(brain_prompt, "sys", SimpleNamespace(platform="win32"))
    planner = brain_prompt.system_prompt()
    assert "SCROLL vs PAGE-TURN RULE" in planner
    assert "向下翻页" in planner
    assert "向下滚动" in planner

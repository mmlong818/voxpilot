"""Regression tests for v0.3.36 fixes:
1. Win32 compact floating dock vs expanded Settings self-window filtering.
2. OpenAIResponses native computer tool in-band screenshot_only -> computer_call_output continuation
   (eliminates the 6x `wait 120` max_turns loop).
3. OpenAIRealtimeBackend active-response collision guard & prompt-echo filter.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import patch

import pytest

from freefall.act.win32 import (
    _WS_EX_TRANSPARENT,
    is_compact_voxpilot_dock_rect,
    own_window_rects_win32,
)
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.providers.base import Frame, Message
from freefall.providers.openai_computer_use import is_screenshot_only_computer_call
from freefall.providers.openai_responses import OpenAIResponses


def test_compact_dock_vs_expanded_settings_self_window_filter():
    # Compact floating orb (120x64) and reply bubble window (480x220) are compact docks.
    assert is_compact_voxpilot_dock_rect((900, 16, 1020, 80)) is True
    assert is_compact_voxpilot_dock_rect((720, 16, 1200, 236)) is True
    # Expanded Settings / Onboarding dialog (560x560) is NOT compact — still blocked from AI clicks.
    assert is_compact_voxpilot_dock_rect((680, 16, 1240, 576)) is False

    fake_windows = [
        (101, (720, 16, 1200, 236), 0),  # compact floating dock (opaque)
        (102, (720, 16, 1200, 236), _WS_EX_TRANSPARENT),  # click-through dock
        (103, (680, 16, 1240, 576), 0),  # expanded Settings dialog
    ]
    with patch("freefall.act.win32._enum_voxpilot_windows_win32", return_value=fake_windows):
        # Default blocking list ONLY protects expanded Settings, NEVER blocks top-center webpage buttons behind compact dock.
        assert own_window_rects_win32() == [(680, 16, 1240, 576)]
        # Explicit include_compact_dock=True sees opaque compact dock too, while still skipping WS_EX_TRANSPARENT.
        assert own_window_rects_win32(include_compact_dock=True) == [
            (720, 16, 1200, 236),
            (680, 16, 1240, 576),
        ]


def test_is_screenshot_only_computer_call():
    assert is_screenshot_only_computer_call(
        {"type": "computer_call", "call_id": "c1", "actions": [{"type": "screenshot"}]}
    ) is True
    assert is_screenshot_only_computer_call(
        {"type": "computer_call", "call_id": "c2", "action": {"type": "screenshot"}}
    ) is True
    assert is_screenshot_only_computer_call(
        {"type": "computer_call", "call_id": "c3", "actions": [{"type": "click", "x": 100, "y": 200}]}
    ) is False
    assert is_screenshot_only_computer_call(
        {
            "type": "computer_call",
            "call_id": "c4",
            "actions": [{"type": "screenshot"}],
            "pending_safety_checks": [{"message": "confirm"}],
        }
    ) is False


class _FakeSSEResponse:
    def __init__(self, events: list[dict], status_code: int = 200):
        self._events = events
        self.status_code = status_code
        self.is_success = 200 <= status_code < 300

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aread(self):
        return b"{}"

    async def aiter_lines(self):
        for ev in self._events:
            yield "data: " + json.dumps(ev)
        yield "data: [DONE]"


def test_openai_responses_fulfills_screenshot_only_computer_call_in_band():
    """When GPT-6.1 Terra emits a screenshot-only computer_call on hop 1, OpenAIResponses
    immediately replies with computer_call_output carrying the attached frame so hop 2 emits
    the real click action in the SAME turn instead of looping `wait 120` 6 times."""
    seen_bodies: list[dict] = []

    hop1_events = [
        {
            "type": "response.output_item.done",
            "item": {
                "type": "computer_call",
                "call_id": "call_shot_1",
                "actions": [{"type": "screenshot"}],
            },
        },
        {
            "type": "response.completed",
            "response": {"output": [], "usage": {"input_tokens": 10, "output_tokens": 5}},
        },
    ]
    hop2_events = [
        {
            "type": "response.output_item.done",
            "item": {
                "type": "computer_call",
                "call_id": "call_click_2",
                "actions": [{"type": "click", "x": 889, "y": 449, "button": "left"}],
            },
        },
        {
            "type": "response.completed",
            "response": {"output": [], "usage": {"input_tokens": 12, "output_tokens": 8}},
        },
    ]

    class _FakeClient:
        def stream(self, method, url, headers=None, json=None):
            seen_bodies.append(json)
            if len(seen_bodies) == 1:
                return _FakeSSEResponse(hop1_events)
            return _FakeSSEResponse(hop2_events)

    provider = OpenAIResponses("gpt-6.1-terra", api_key="test-key", computer_use=True)
    frame = Frame(jpeg=b"\xff\xd8\xff\xd9", width=1920, height=1080, t=1.0)

    async def _run():
        out = []
        with patch("freefall.providers.openai_responses._http.client", return_value=_FakeClient()):
            async for chunk in provider.stream([Message("user", "点击下载")], images=(frame,)):
                out.append(chunk.strip())
        return out

    lines = asyncio.run(_run())
    assert lines == ["click 889 449"]
    assert len(seen_bodies) == 2
    hop2_input = seen_bodies[1]["input"]
    assert any(
        isinstance(item, dict) and item.get("type") == "computer_call_output" and item.get("call_id") == "call_shot_1"
        for item in hop2_input
    )


def test_realtime_absorbs_active_response_error_and_filters_prompt_echo():
    sent: list[dict] = []
    incoming = [
        json.dumps({"type": "response.created"}),
        json.dumps(
            {
                "type": "error",
                "error": {
                    "code": "conversation_already_has_active_response",
                    "message": "Conversation already has an active response in progress.",
                },
            }
        ),
        json.dumps(
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "简体中文桌面语音控制指令，保留英文名与数字。",
            }
        ),
        json.dumps(
            {
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "点击下载",
            }
        ),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ]

    class _FakeWS:
        def __init__(self):
            self._idx = 0

        async def send(self, raw: str):
            sent.append(json.loads(raw))

        async def recv(self):
            if self._idx >= len(incoming):
                from websockets.exceptions import ConnectionClosedOK
                from websockets.frames import Close

                raise ConnectionClosedOK(Close(1000, "done"), None)
            val = incoming[self._idx]
            self._idx += 1
            return val

    backend = OpenAIRealtimeBackend("gpt-realtime-2.1", api_key="test-key")
    backend._ws = _FakeWS()

    async def _collect():
        evs = []
        async for ev in backend.events():
            evs.append(ev)
            if ev.kind == "closed":
                break
        return evs

    evs = asyncio.run(_collect())
    # Benign active-response error must NOT surface as a user-visible error banner!
    assert not any(ev.kind == "error" and "active_response" in ev.text for ev in evs)
    # Prompt echo must be filtered; real user transcript "点击下载" passes through.
    transcripts = [ev.text for ev in evs if ev.kind == "transcript_in" and ev.final]
    assert transcripts == ["点击下载"]
    # Session transcription prompt is short (no command-example list that Whisper echoes on silence).
    upd = backend.session_update("sys", [])
    prompt = upd["session"]["audio"]["input"]["transcription"]["prompt"]
    assert "打开计算器" not in prompt

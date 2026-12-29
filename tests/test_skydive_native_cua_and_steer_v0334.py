"""Tests for v0.3.34 full Skydive + Codex parity upgrade:
1. Live desktop action primitives (right_click, hover, drag, win+d), multi-ref resolution,
   and blank-area grounding ("桌面空白处") without UIA hijack.
2. Codex-style two-layer delegation and live mid-task steering (`Brain.steer`, `Session.steer`,
   `LiveAgent.tool_task("steer" / "delegate")`, WebRTC `handle_live_tool_call`).
3. OpenAI Responses API native `computer` tool (`openai_computer_use.py` + `OpenAIResponses`),
   including batched `computer_call`, `open_app`/`close_app`, safety checks, plain-text completion,
   automatic HTTP 400 fallback with prompt swap, and end-to-end "在桌面建立一个 txt 文档" run.
"""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from freefall.act.events import HeldState
from freefall.act.executor import ExecResult
from freefall.brain.loop import Brain, BrainConfig
from freefall.brain.prompt import build_context, native_computer_system_prompt, system_prompt
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.config import Config
from freefall.live.agent import LIVE_PROMPT, TOOLS, LiveAgent
from freefall.live.resolve import Found, ProviderGrounder, Resolver, is_blank_area_target
from freefall.providers import _http, get_provider
from freefall.providers.base import Message
from freefall.providers.openai_computer_use import (
    OPENAI_COMPUTER_TOOLS,
    computer_action_to_lines,
    computer_call_item_to_lines,
    finalize_text_as_commands,
    function_call_item_to_lines,
    normalize_openai_key,
    supports_native_computer_tool,
)
from freefall.providers.openai_responses import OpenAIResponses
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.server.session import Session
from freefall.types import Frame


def _frame(seq: int = 1, w: int = 1280, h: int = 720) -> Frame:
    return Frame(jpeg=b"\xff\xd8\xff\xd9", width=w, height=h, t=float(seq), seq=seq, changed=True)


# ---------------------------------------------------------------------------
# Pillar 1: Live desktop primitives & blank-area grounding
# ---------------------------------------------------------------------------
def test_live_prompt_and_tools_expose_desktop_primitives_and_steering():
    assert "right_click @\"target\"" in LIVE_PROMPT
    assert "hover @\"target\"" in LIVE_PROMPT
    assert "drag @\"from\" @\"to\"" in LIVE_PROMPT
    assert "WINDOWS DESKTOP & RIGHT-CLICK MENU RULE" in LIVE_PROMPT
    assert "TWO-LAYER DELEGATION & LIVE STEERING RULE" in LIVE_PROMPT
    assert "SCROLL vs PAGE-TURN RULE" in LIVE_PROMPT
    assert "NEVER emit `press pagedown`" in LIVE_PROMPT

    task_tool = next(t for t in TOOLS if t.name == "task")
    ops = task_tool.parameters["properties"]["op"]["enum"]
    assert "delegate" in ops and "steer" in ops and "stop" in ops

    act_tool = next(t for t in TOOLS if t.name == "act")
    assert "right_click" in act_tool.description
    assert "hover" in act_tool.description
    assert "drag" in act_tool.description


def test_is_blank_area_target_distinguishes_empty_desktop_from_real_controls():
    assert is_blank_area_target("桌面空白处") is True
    assert is_blank_area_target("桌面空白区域") is True
    assert is_blank_area_target("桌面背景") is True
    assert is_blank_area_target("empty desktop space") is True
    assert is_blank_area_target("blank area") is True
    assert is_blank_area_target("desktop wallpaper") is True

    # Real UI items must NOT be hijacked as blank area.
    assert is_blank_area_target("空白文档") is False
    assert is_blank_area_target("新建空白演示文稿") is False
    assert is_blank_area_target("桌面") is False  # Explorer sidebar folder
    assert is_blank_area_target("文本文档") is False
    assert is_blank_area_target("新建按钮") is False


def test_resolver_blank_area_skips_ax_and_falls_back_safely():
    async def _run():
        ax_calls = []

        async def _ax():
            ax_calls.append(1)
            return [{"role": "AXButton", "title": "桌面", "x": 10, "y": 10, "w": 80, "h": 30}]

        # 1. With a grounder: skips AX, uses blank-area prompt, returns grounded pixel.
        seen_msgs = []

        class _FakeProvider:
            name = "fake:grounder"
            timing = None

            async def stream(self, msgs, images=(), max_tokens=512):
                seen_msgs.extend(msgs)
                yield "click 910 380\n"

        grounder = object.__new__(ProviderGrounder)
        grounder.spec = "fake:grounder"
        grounder.provider = _FakeProvider()
        grounder.name = "fake:grounder"
        grounder.calls = 0
        grounder.input_tokens = 0
        grounder.output_tokens = 0

        res = Resolver(_ax, grounder, lambda: _frame(1, 1280, 720))
        found = await res.find("桌面空白处")
        assert found is not None
        assert (found.x, found.y) == (910, 380)
        assert ax_calls == []
        assert any("blank/empty" in m.content for m in seen_msgs)

        # 2. Without grounder: returns safe unobstructed fallback away from top dock and taskbar.
        res_no_grounder = Resolver(_ax, None, lambda: _frame(1, 1920, 1080))
        fb = await res_no_grounder.find("桌面空白处")
        assert fb is not None
        assert fb.via == "blank-fallback"
        assert 48 <= fb.x <= 1920 - 48
        assert 96 <= fb.y <= 1080 - 84
        assert ax_calls == []

    asyncio.run(_run())


def test_live_agent_resolve_line_handles_right_click_hover_and_multi_ref_drag():
    async def _run():
        cfg = Config(provider="fake:demo", decider="fake:low")
        s = Session(cfg, host_exec=False)
        s.ring.push(_frame(1, 1280, 720))

        lookup = {
            "桌面空白处": Found(860, 340, "桌面空白处", "grounder:test", 12.0),
            "新建": Found(900, 520, "新建", "ax", 4.0),
            "图标A": Found(120, 180, "图标A", "ax", 4.0),
            "回收站": Found(120, 620, "回收站", "ax", 4.0),
        }

        class _FakeResolver:
            stats = {"ax": 0, "ax_choice": 0, "grounder": 0, "miss": 0}

            async def find(self, target, wait_s=1.5):
                return lookup.get(target)

        backend = SimpleNamespace(name="fake:live", model="fake", max_fps=1.0, send_text=AsyncMock())
        agent = LiveAgent(s, backend, _FakeResolver(), decider=None)

        line_rc, err = await agent._resolve_line('right_click @"桌面空白处"')
        assert err is None
        assert line_rc == "click 860 340 right"

        line_hv, err = await agent._resolve_line('hover @"新建"')
        assert err is None
        assert line_hv == "move 900 520"

        line_drag, err = await agent._resolve_line('drag @"图标A" @"回收站"')
        assert err is None
        assert line_drag == "drag 120 180 120 620"

        # Raw coordinates never referenced before must still be refused.
        bad_line, err = await agent._resolve_line("right_click 50 50")
        assert bad_line is None
        assert err and "not raw coordinates" in err

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Pillar 2: Codex two-layer delegation & live mid-task Steer
# ---------------------------------------------------------------------------
def test_brain_steer_interrupts_without_idle_wait_and_injects_feedback():
    async def _run():
        ring = FrameRing(4)
        ring.push(_frame(1))
        clock = SessionClock()
        seen_prompts: list[str] = []
        executed: list[str] = []
        turn_idx = 0

        class _SteeringProvider:
            name = "fake:steer"
            timing = None

            async def stream(self, messages, images=(), tools=(), max_tokens=800):
                nonlocal turn_idx
                turn_idx += 1
                seen_prompts.append(messages[-1].content)
                if turn_idx == 1:
                    yield "wait 50\n"
                    # Simulate user speaking mid-turn!
                    brain.steer("文件名改成日报.txt")
                    yield 'done "old summary"\n'
                else:
                    yield 'type "日报.txt"\n'
                    yield 'done "已按新要求命名为日报.txt"\n'

        class _FakeSink:
            def __init__(self):
                self.held = HeldState()
                self.killswitch = KillSwitch()

            async def execute(self, cmd, frame):
                executed.append(cmd.raw)
                return ExecResult(command=cmd, events=[])

            def release_all(self):
                return []

        # user_idle returns 0.0 -> if steer accidentally entered the manual takeover branch,
        # it would stall forever waiting for 1.5s idle!
        brain = Brain(
            provider=_SteeringProvider(),
            decider=None,
            ring=ring,
            executor=_FakeSink(),
            gate=SafetyGate(decider=None, live=False),
            clock=clock,
            user_idle=lambda: 0.0,
            config=BrainConfig(dry_run=True, verify_done=False, max_turns=4, replan_check=False),
        )
        res = await asyncio.wait_for(brain.run("在桌面建一个 txt 文档"), timeout=2.0)
        assert res.status == "done"
        assert "日报.txt" in (res.summary or "")
        assert turn_idx == 2
        assert any("LIVE USER STEERING" in p and "日报.txt" in p for p in seen_prompts[1:])
        assert 'type "日报.txt"' in executed

    asyncio.run(_run())


def test_session_steer_and_live_delegate_auto_steer_active_task():
    async def _run():
        ws = MagicMock()
        sent = []

        async def _send(raw):
            sent.append(json.loads(raw))

        ws.send = AsyncMock(side_effect=_send)
        cfg = Config(provider="fake:demo", decider="fake:low")
        s = Session(cfg, ws=ws, host_exec=True)
        await s.create({"modes": ["dry-run", "drive"], "drive_consent": True, "mode": "drive", "displays": []})

        # Simulate an active background task with an attached Brain.
        steered_calls = []
        fake_brain = SimpleNamespace(steer=lambda txt: steered_calls.append(txt))
        gate_ev = asyncio.Event()

        async def _hold_job():
            await gate_ev.wait()

        s.active_brain = fake_brain
        s.current = 7
        s.job = asyncio.create_task(_hold_job())

        try:
            # 1. Direct Session.steer()
            out = await s.steer("改成周报.txt")
            assert out == {"steered": True, "task_id": 7, "state": "active"}
            assert steered_calls == ["改成周报.txt"]

            # 2. LiveAgent tool_task("delegate", ...) auto-steers instead of failing with busy!
            backend = SimpleNamespace(name="fake:live", model="fake", max_fps=1.0, send_text=AsyncMock())
            agent = LiveAgent(s, backend, Resolver(None, None, lambda: None), decider=None)
            t_res = await agent.tool_task("delegate", "顺便放到工作文件夹里")
            assert t_res["ok"] is True
            assert t_res["steered"] is True
            assert steered_calls[-1] == "顺便放到工作文件夹里"

            # 3. WebRTC DataChannel live.tool.call task(op="steer") + multi-ref drag
            await s.handle_live_tool_call(
                {"call_id": "c_steer", "name": "task", "args": {"op": "steer", "text": "记得回车确认"}}
            )
            assert steered_calls[-1] == "记得回车确认"
            assert any(
                ev["type"] == "live.tool.result"
                and ev["data"]["call_id"] == "c_steer"
                and ev["data"]["result"].get("steered") is True
                for ev in sent
            )

            # 4. host_exec input.text.append while job is active steers instead of raising busy!
            await s.receive(json.dumps({"type": "input.text.append", "data": {"text": "再加一行日期"}}))
            assert steered_calls[-1] == "再加一行日期"
        finally:
            gate_ev.set()
            await asyncio.gather(s.job, return_exceptions=True)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Pillar 3: OpenAI Responses API native `computer` tool
# ---------------------------------------------------------------------------
def test_supports_native_computer_tool_and_session_auto_enable(monkeypatch):
    from freefall.act.quartz import DryRunBackend
    from freefall.server import dispatch as dispatch_mod

    monkeypatch.setattr(dispatch_mod, "make_input_backend", lambda live=False: DryRunBackend())

    assert supports_native_computer_tool("gpt-6.1-terra") is True
    assert supports_native_computer_tool("gpt-6.2-sol") is True
    assert supports_native_computer_tool("gpt-6.3-astra") is True
    assert supports_native_computer_tool("gpt-5.4") is True
    assert supports_native_computer_tool("gpt-6-luna") is False
    assert supports_native_computer_tool("gpt-4o") is False
    assert supports_native_computer_tool("gpt-realtime-2.1") is False
    assert supports_native_computer_tool("gpt-6.1-terra", "https://proxy.example.com/v1") is False

    explicit = get_provider("openai-computer-use:gpt-6.1-terra", Config())
    assert explicit.uses_native_computer_tool is True
    assert explicit.name == "openai-computer-use:gpt-6.1-terra"

    cfg = Config(provider="openai:gpt-6.1-terra", decider="fake:low")
    # host_exec=True + planning=True -> auto-enabled!
    s_host = Session(cfg, host_exec=True)
    s_host.mode = "drive"
    b_plan = s_host.brain(planning=True)
    assert b_plan.provider.uses_native_computer_tool is True
    # Guide mode -> never enabled.
    s_host.mode = "guide"
    b_guide = s_host.brain(planning=True)
    assert b_guide.provider.uses_native_computer_tool is False
    # Non-host test sessions stay backward-compatible (False).
    s_remote = Session(cfg, host_exec=False)
    b_remote = s_remote.brain(planning=True)
    assert b_remote.provider.uses_native_computer_tool is False


def test_openai_computer_actions_and_helper_functions_translation():
    assert normalize_openai_key("CTRL", platform="win32") == "ctrl"
    assert normalize_openai_key("META", platform="win32") == "win"
    assert normalize_openai_key("META", platform="darwin") == "cmd"
    assert normalize_openai_key("ENTER") == "return"
    assert normalize_openai_key("DELETE") == "forwarddelete"
    assert normalize_openai_key("BACKSPACE") == "backspace"

    assert computer_action_to_lines({"type": "click", "x": 800, "y": 400, "button": "right"}, width=1280, height=720) == [
        "click 800 400 right"
    ]
    assert computer_action_to_lines({"type": "click", "x": 9999, "y": -5, "button": "wheel"}, width=1280, height=720) == [
        "click 1279 0 middle"
    ]
    assert computer_action_to_lines(
        {"type": "click", "x": 100, "y": 200, "button": "left", "keys": ["SHIFT"]}, width=1280, height=720
    ) == ["hold shift", "click 100 200", "release shift"]
    assert computer_action_to_lines({"type": "double_click", "x": 50, "y": 60}, width=1280, height=720) == ["double 50 60"]
    assert computer_action_to_lines({"type": "triple_click", "x": 50, "y": 60}, width=1280, height=720) == [
        "click 50 60 left x3"
    ]
    assert computer_action_to_lines({"type": "move", "x": 300, "y": 400}, width=1280, height=720) == ["move 300 400"]
    assert computer_action_to_lines(
        {"type": "drag", "path": [{"x": 10, "y": 20}, {"x": 50, "y": 60}, {"x": 100, "y": 120}]},
        width=1280,
        height=720,
    ) == ["drag 10 20 50 60 100 120"]
    assert computer_action_to_lines(
        {"type": "scroll", "x": 640, "y": 360, "scroll_x": 0, "scroll_y": 3}, width=1280, height=720
    ) == ["scroll 640 360 0 360"]
    assert computer_action_to_lines({"type": "type", "text": 'hello "world"'}, width=1280, height=720) == [
        'type "hello \\"world\\""'
    ]
    assert computer_action_to_lines(
        {"type": "keypress", "keys": ["META", "d"]}, width=1280, height=720, platform="win32"
    ) == ["press win+d"]
    assert computer_action_to_lines({"type": "keypress", "keys": ["a", "b"]}, width=1280, height=720) == [
        "press a",
        "press b",
    ]
    assert computer_action_to_lines({"type": "wait", "ms": 350}, width=1280, height=720) == ["wait 350"]

    # Batched GA computer_call
    batched = {
        "type": "computer_call",
        "call_id": "call_1",
        "actions": [
            {"type": "move", "x": 850, "y": 520},
            {"type": "wait", "ms": 350},
        ],
    }
    assert computer_call_item_to_lines(batched, width=1280, height=720) == ["move 850 520", "wait 350"]

    # Safety check blocks blind execution!
    unsafe = {
        "type": "computer_call",
        "pending_safety_checks": [{"id": "sc_1", "code": "irreversible", "message": "即将删除系统文件"}],
        "actions": [{"type": "click", "x": 100, "y": 100}],
    }
    safe_lines = computer_call_item_to_lines(unsafe, width=1280, height=720)
    assert len(safe_lines) == 1 and safe_lines[0].startswith('say "需要你的安全确认：')

    # Screenshot-only computer_call -> wait 120
    shot_only = {"type": "computer_call", "actions": [{"type": "screenshot"}]}
    assert computer_call_item_to_lines(shot_only, width=1280, height=720) == ["wait 120"]

    # Hybrid open_app / close_app function tools
    assert function_call_item_to_lines({"name": "open_app", "arguments": '{"name": "计算器"}'}) == ['open "计算器"']
    assert function_call_item_to_lines(
        {"name": "close_app", "arguments": '{"target": "网易云音乐", "quit_tray": true}'}
    ) == ['quit "网易云音乐"']
    assert function_call_item_to_lines({"name": "close_app", "arguments": '{"target": "tab"}'}) == ['close "tab"']

    # Tool-free completion message -> done "..."
    assert finalize_text_as_commands("已在桌面新建好 txt 文档。", width=1280, height=720) == [
        'done "已在桌面新建好 txt 文档。"'
    ]


def _sse_lines(events: list[dict]) -> list[str]:
    return [f"data: {json.dumps(ev, ensure_ascii=False)}" for ev in events]


def test_openai_responses_native_computer_sse_and_http_400_fallback(monkeypatch):
    async def _run():
        captured_bodies: list[dict] = []
        responses_queue: list[tuple[int, list[str], str]] = []

        class _FakeResponse:
            def __init__(self, status: int, lines: list[str], body_text: str = ""):
                self.status_code = status
                self.is_success = 200 <= status < 300
                self._lines = lines
                self._body_text = body_text

            async def aread(self) -> bytes:
                return self._body_text.encode("utf-8")

            async def aiter_lines(self):
                for ln in self._lines:
                    yield ln

        class _FakeClient:
            @asynccontextmanager
            async def stream(self, method, url, headers=None, json=None):
                captured_bodies.append(json)
                st, lns, err_txt = responses_queue.pop(0)
                yield _FakeResponse(st, lns, err_txt)

        monkeypatch.setattr(_http, "client", lambda _base: _FakeClient())

        # 1. Native computer_call + function_call SSE streaming
        p = OpenAIResponses("gpt-6.1-terra", api_key="sk-test", computer_use=True)
        responses_queue.append(
            (
                200,
                _sse_lines(
                    [
                        {
                            "type": "response.output_item.done",
                            "item": {
                                "type": "computer_call",
                                "call_id": "call_rc",
                                "actions": [{"type": "click", "x": 800, "y": 400, "button": "right"}],
                            },
                        },
                        {
                            "type": "response.completed",
                            "response": {"usage": {"input_tokens": 120, "output_tokens": 18}},
                        },
                    ]
                ),
                "",
            )
        )
        chunks = [
            c
            async for c in p.stream(
                [Message("system", native_computer_system_prompt(platform="win32")), Message("user", "右键桌面")],
                images=[_frame(1, 1280, 720)],
            )
        ]
        assert "".join(chunks) == "click 800 400 right\n"
        assert captured_bodies[0]["tools"] == list(OPENAI_COMPUTER_TOOLS)
        assert captured_bodies[0]["truncation"] == "auto"

        # 2. Tool-free text completion -> done "..."
        responses_queue.append(
            (
                200,
                _sse_lines(
                    [
                        {"type": "response.output_text.delta", "delta": "已经在桌面建好 "},
                        {"type": "response.output_text.delta", "delta": "test.txt 文档。"},
                        {"type": "response.completed", "response": {"usage": {"input_tokens": 80, "output_tokens": 12}}},
                    ]
                ),
                "",
            )
        )
        chunks_done = [
            c
            async for c in p.stream(
                [Message("system", native_computer_system_prompt(platform="win32")), Message("user", "检查完成")],
                images=[_frame(2, 1280, 720)],
            )
        ]
        assert "".join(chunks_done) == 'done "已经在桌面建好 test.txt 文档。"\n'

        # 3. Graceful HTTP 400 fallback: disables computer_use, swaps prompt to text-command DSL, and succeeds!
        p_fb = OpenAIResponses("gpt-6.1-terra", api_key="sk-test", computer_use=True)
        responses_queue.append(
            (
                400,
                [],
                json.dumps({"error": {"message": "Unsupported tool type: computer for this organization"}}),
            )
        )
        responses_queue.append(
            (
                200,
                _sse_lines(
                    [
                        {"type": "response.output_text.delta", "delta": "click 800 400 right\n"},
                        {"type": "response.completed", "response": {"usage": {"input_tokens": 90, "output_tokens": 10}}},
                    ]
                ),
                "",
            )
        )
        captured_bodies.clear()
        chunks_fb = [
            c
            async for c in p_fb.stream(
                [Message("system", native_computer_system_prompt(platform="win32")), Message("user", "右键桌面")],
                images=[_frame(3, 1280, 720)],
            )
        ]
        assert "".join(chunks_fb) == "click 800 400 right\n"
        assert p_fb.uses_native_computer_tool is False
        assert len(captured_bodies) == 2
        assert "tools" in captured_bodies[0]
        assert "tools" not in captured_bodies[1]
        assert "Reply with command lines ONLY" in captured_bodies[1]["input"][0]["content"]

    asyncio.run(_run())


def test_end_to_end_native_cua_create_desktop_txt_file(monkeypatch):
    """Full multi-turn Brain + OpenAIResponses(computer_use=True) test for '在桌面建立一个 txt 文档'."""
    async def _run():
        monkeypatch.setattr(sys, "platform", "win32")
        ring = FrameRing(8)
        ring.push(_frame(1, 1280, 720))
        clock = SessionClock()
        executed: list[str] = []
        seen_sys_prompts: list[str] = []

        turns = [
            # Turn 1: show desktop
            [
                {
                    "type": "response.output_item.done",
                    "item": {"type": "computer_call", "actions": [{"type": "keypress", "keys": ["META", "d"]}]},
                },
                {"type": "response.completed", "response": {"usage": {}}},
            ],
            # Turn 2: right-click empty desktop area
            [
                {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "computer_call",
                        "actions": [{"type": "click", "x": 860, "y": 360, "button": "right"}],
                    },
                },
                {"type": "response.completed", "response": {"usage": {}}},
            ],
            # Turn 3: hover onto 新建 and wait for cascading submenu
            [
                {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "computer_call",
                        "actions": [{"type": "move", "x": 910, "y": 540}, {"type": "wait", "ms": 350}],
                    },
                },
                {"type": "response.completed", "response": {"usage": {}}},
            ],
            # Turn 4: click 文本文档, name it, press Enter
            [
                {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "computer_call",
                        "actions": [
                            {"type": "click", "x": 1080, "y": 620, "button": "left"},
                            {"type": "type", "text": "测试文档"},
                            {"type": "keypress", "keys": ["ENTER"]},
                        ],
                    },
                },
                {"type": "response.completed", "response": {"usage": {}}},
            ],
            # Turn 5: plain-text completion -> auto-translated to done "..."
            [
                {"type": "response.output_text.delta", "delta": "已在桌面新建好「测试文档.txt」。"},
                {"type": "response.completed", "response": {"usage": {}}},
            ],
        ]

        class _FakeResponse:
            status_code = 200
            is_success = True

            def __init__(self, evs):
                self._lines = _sse_lines(evs)

            async def aiter_lines(self):
                for ln in self._lines:
                    yield ln

        class _FakeClient:
            @asynccontextmanager
            async def stream(self, method, url, headers=None, json=None):
                seen_sys_prompts.append(json["input"][0]["content"])
                yield _FakeResponse(turns.pop(0))

        monkeypatch.setattr(_http, "client", lambda _base: _FakeClient())

        class _FakeSink:
            def __init__(self):
                self.held = HeldState()
                self.killswitch = KillSwitch()

            async def execute(self, cmd, frame):
                executed.append(cmd.raw)
                return ExecResult(command=cmd, events=[])

            def release_all(self):
                return []

        prov = OpenAIResponses("gpt-6.1-terra", api_key="sk-test", computer_use=True)
        brain = Brain(
            provider=prov,
            decider=None,
            ring=ring,
            executor=_FakeSink(),
            gate=SafetyGate(decider=None, live=False),
            clock=clock,
            config=BrainConfig(dry_run=True, verify_done=False, max_turns=8, replan_check=False),
        )
        res = await brain.run("在桌面建立一个 txt 文档")
        assert res.status == "done"
        assert "测试文档.txt" in (res.summary or "")
        assert seen_sys_prompts and "native `computer` tool" in seen_sys_prompts[0]
        assert executed == [
            "press win+d",
            "click 860 360 right",
            "move 910 540",
            "wait 350",
            "click 1080 620",
            'type "测试文档"',
            "press return",
            'done "已在桌面新建好「测试文档.txt」。"',
        ]

    asyncio.run(_run())

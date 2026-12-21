"""Offline tests for v0.3.22: NVIDIA NOCA scope controls & OpenAI gpt-live-1.2 live backend."""
from __future__ import annotations

import asyncio
import base64
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from freefall.act.events import HeldState
from freefall.act.executor import ExecResult
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.capturer import Capturer
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.base import Answer
from freefall.live import LiveAgent, make_backend
from freefall.live.base import LiveEvent
from freefall.live.openai_live import OpenAILiveBackend
from freefall.live.resolve import Resolver
from freefall.safety.gate import SafetyGate, Verdict
from freefall.safety.killswitch import KillSwitch
from freefall.server.dispatch import WireGate, WireSink, window_drifted
from freefall.server.session import Session
from freefall.types import DisplayGeometry, Frame, ToolSpec


def _make_jpeg(color: tuple[int, int, int], size=(120, 80)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_frame(seq: int, color=(240, 240, 240), *, t: float = 1.0, fg: dict | None = None) -> Frame:
    meta = {"display": 1}
    if fg is not None:
        meta["fg_window"] = fg
    return Frame(jpeg=_make_jpeg(color), width=120, height=80, t=t, seq=seq, meta=meta)


# ------------------------------------------------------------------ Control A
def test_window_drifted_checks_hwnd_app_and_geometry():
    base = {"hwnd": 1001, "app": "notepad", "rect": [100, 100, 700, 500], "is_self": False}
    assert window_drifted(base, dict(base)) is None
    assert window_drifted(base, {**base, "rect": [110, 105, 710, 505]}) is None  # small jitter OK
    assert window_drifted(base, None) is None
    assert window_drifted(base, {**base, "is_self": True}) is None

    hwnd_drift = window_drifted(base, {"hwnd": 2002, "app": "WeChat", "rect": [0, 0, 500, 400], "is_self": False})
    assert hwnd_drift and "WeChat" in hwnd_drift

    move_drift = window_drifted(base, {**base, "rect": [220, 100, 820, 500]})
    assert move_drift and "120px" in move_drift


def test_capturer_attaches_fg_window_and_forces_frame_on_hwnd_change():
    class _StaticBackend:
        name = "mock"

        def grab(self, display, max_edge):
            return Image.new("RGB", (64, 48), (120, 120, 120))

    clock = SessionClock()
    ring = FrameRing(8)
    current_fg = {"hwnd": 111, "app": "notepad", "title": "Untitled", "rect": [0, 0, 600, 400], "is_self": False}
    cap = Capturer(
        _StaticBackend(),
        DisplayGeometry(1, 64, 48, 64, 48, 1.0),
        clock,
        ring,
        fg_window_provider=lambda: dict(current_fg),
    )

    f1 = cap.capture_once()
    assert f1 is not None
    assert f1.meta["fg_window"]["hwnd"] == 111

    # Identical pixels + identical hwnd -> gate skips frame
    assert cap.capture_once() is None

    # Identical pixels + sudden foreground popup hwnd change -> forced fresh frame!
    current_fg["hwnd"] = 222
    current_fg["app"] = "PopupAlert"
    f2 = cap.capture_once()
    assert f2 is not None
    assert f2.changed is True
    assert f2.meta["fg_window"]["hwnd"] == 222


def test_wiresink_observation_bound_preflight_blocks_popup_hijack():
    async def _run():
        cfg = Config(dry_run=False, provider="openai:gpt-6.1-terra")
        sess = Session(cfg, ws=None, host_exec=True)
        sess.local = False  # exercise host_exec wire path
        sess.modes = {"dry-run", "drive"}
        sess.consent = True
        sess.mode = "drive"
        sess.mouse_speed = "fast"
        sess.cmd_id = "c_0001"

        emitted = []

        async def fake_emit(kind, **data):
            emitted.append((kind, data))

        sess.emit = fake_emit

        fg_now = {"hwnd": 1001, "app": "calc", "rect": [0, 0, 400, 500], "is_self": False}
        sess.fg_window_provider = lambda: dict(fg_now)

        from freefall.act.quartz import DryRunBackend

        with patch("freefall.server.dispatch.make_input_backend", return_value=DryRunBackend()):
            sink = WireSink(sess)
        sink.live = True

        posted_cmds = []

        async def fake_super_exec(self, cmd, frame):
            posted_cmds.append(cmd.raw)
            return ExecResult(cmd, posted_t=sess.clock.now(), injected=True)

        frame = _make_frame(1, fg={"hwnd": 1001, "app": "calc", "rect": [0, 0, 400, 500], "is_self": False})
        sess.ring.push(frame)

        with patch("freefall.act.executor.Executor.execute", new=fake_super_exec):
            # 1. Matching foreground window -> executes cleanly
            ok_res = await sink.execute(parse_line("click 40 40"), frame)
            assert ok_res.error is None
            assert posted_cmds == ["click 40 40"]

            # 2. Sudden popup hijacks foreground -> preflight blocks click BEFORE OS injection!
            fg_now["hwnd"] = 9999
            fg_now["app"] = "SystemPopup"
            blocked = await sink.execute(parse_line("click 40 40"), frame)
            assert blocked.error and blocked.error.startswith("observation_stale:")
            assert "SystemPopup" in blocked.error
            assert len(posted_cmds) == 1  # NOT executed!

            # 3. `open` intentionally switches windows -> NOT blocked by preflight
            open_res = await sink.execute(parse_line('open "notepad"'), frame)
            assert open_res.error is None
            assert len(posted_cmds) == 2

    asyncio.run(_run())


# ------------------------------------------------------------------ Control B
def test_wiregate_exact_call_approval_lock_invalidates_drifted_window_and_pixels():
    async def _run():
        cfg = Config(dry_run=False, provider="openai:gpt-6.1-terra")
        sess = Session(cfg, ws=None, host_exec=True)
        sess.modes = {"dry-run", "drive"}
        sess.consent = True
        sess.mode = "drive"
        sess.cmd_id = "c_0001"

        emitted = []

        async def fake_emit(kind, **data):
            emitted.append((kind, data))

        sess.emit = fake_emit

        fg_state = {"hwnd": 500, "app": "Mail", "rect": [0, 0, 800, 600], "is_self": False}
        sess.fg_window_provider = lambda: dict(fg_state)
        f1 = _make_frame(1, color=(240, 240, 240), fg=dict(fg_state))
        sess.ring.push(f1)

        gate = WireGate(sess, decider=None)
        cmd = parse_line("click 60 40")
        verdict = Verdict("confirm", risk=0.9, reason="send email")

        # Case 1: Nothing changes while user approves -> allowed
        async def approve_clean(key, kind, timeout, **data):
            return True

        sess.request = approve_clean
        assert await gate.ask(cmd, verdict) is True

        # Case 2: Foreground window switches during approval wait -> auto-invalidated!
        async def approve_after_window_hijack(key, kind, timeout, **data):
            fg_state["hwnd"] = 777
            fg_state["app"] = "BankApp"
            return True

        sess.request = approve_after_window_hijack
        assert await gate.ask(cmd, verdict) is False
        assert gate.last_invalidation_reason and "BankApp" in gate.last_invalidation_reason
        assert any(k == "say" and "自动作废本次授权" in d.get("text", "") for k, d in emitted)

        # Case 3: Same window, but target pixels change drastically during wait -> auto-invalidated!
        fg_state["hwnd"] = 500
        fg_state["app"] = "Mail"
        emitted.clear()

        async def approve_after_pixel_shift(key, kind, timeout, **data):
            sess.ring.push(_make_frame(2, color=(15, 15, 15), t=2.0, fg=dict(fg_state)))
            return True

        sess.request = approve_after_pixel_shift
        assert await gate.ask(cmd, verdict) is False
        assert gate.last_invalidation_reason and "像素差" in gate.last_invalidation_reason

    asyncio.run(_run())


# ------------------------------------------------------------------ Control C
def test_brain_inflight_reconciliation_blocks_blind_replay_and_gates_done_with_receipt():
    async def _run():
        clock = SessionClock()
        ring = FrameRing(8)
        ring.push(_make_frame(1, color=(200, 200, 200), t=0.5, fg={"hwnd": 10, "app": "Mail", "is_self": False}))

        class _ScriptedProvider:
            name = "test-provider"
            coordinate_space = "pixels"
            timing = None

            def __init__(self):
                self.turn = 0
                self.contexts = []

            async def stream(self, messages, images=(), max_tokens=600):
                self.turn += 1
                self.contexts.append(messages[-1].content)
                if self.turn == 1:
                    # Irreversible risky command triggers uncertain execution error
                    yield 'click 50 40\n'
                elif self.turn == 2:
                    # Blindly tries to replay the exact same click AND declare done on the SAME frame!
                    yield 'click 50 40\ndone "sent email"\n'
                else:
                    # After a newer frame arrives, visually verified done passes!
                    ring.push(_make_frame(2, color=(220, 220, 220), t=1.5, fg={"hwnd": 10, "app": "Mail", "is_self": False}))
                    yield 'done "verified email sent"\n'

        class _UncertainSink:
            def __init__(self):
                self.held = HeldState()
                self.killswitch = KillSwitch()
                self.click_calls = 0

            async def execute(self, cmd, frame):
                if cmd.verb == "click":
                    self.click_calls += 1
                    return ExecResult(cmd, error="no acknowledgement")
                return ExecResult(cmd, posted_t=clock.now())

            def release_all(self):
                return []

        class _HighRiskDecider:
            name = "mock-decider"

            async def decide(self, questions, *, text="", images=()):
                out = []
                for q in questions:
                    if q.name == "step_done":
                        out.append(Answer(q.name, q.kind, probability=0.94, backend="mock"))
                    else:
                        out.append(Answer(q.name, q.kind, score=4.0, backend="mock"))
                return out

        async def auto_confirm(cmd, verdict):
            return True

        gate = SafetyGate(_HighRiskDecider(), live=True, confirm=auto_confirm, mode="mutating", confirmations=True)
        sink = _UncertainSink()
        provider = _ScriptedProvider()
        brain = Brain(
            provider=provider,
            decider=_HighRiskDecider(),
            ring=ring,
            executor=sink,
            gate=gate,
            clock=clock,
            config=BrainConfig(dry_run=False, max_turns=4, verify_done=True, early_done_threshold=None, replan_check=False, app_response_timeout_s=0.02),
        )

        res = await brain.run("send the invoice email")
        # Turn 1 ran click once -> uncertain; Turn 2 blind replay was BLOCKED (click_calls stays 1!) and done was REFUSED!
        assert sink.click_calls == 1
        assert "RECONCILIATION REQUIRED" in provider.contexts[1]
        assert any(e["status"] == "reconciled" for e in brain._inflight_ledger)
        assert res.status == "done"
        assert "验证回执：" in res.evidence_receipt
        assert "已核对最新画面 #2" in res.evidence_receipt
        assert "结果校验 94%" in res.evidence_receipt
        assert "已核对 1 项高危在途动作" in res.evidence_receipt

    asyncio.run(_run())


# -------------------------------------------------------------- GPT-Live-1.2
class _FakeLiveWS:
    def __init__(self, incoming: list[dict]):
        self.sent: list[dict] = []
        self._incoming = list(incoming)

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        if not self._incoming:
            await asyncio.sleep(0.05)
            return json.dumps({"type": "session.closed", "usage": {"active_audio_seconds": 12}})
        return json.dumps(self._incoming.pop(0))


class _FakeConnectCM:
    def __init__(self, ws: _FakeLiveWS):
        self.ws = ws
        self.closed = False

    async def __aenter__(self):
        return self.ws

    async def __aexit__(self, exc_type, exc, tb):
        self.closed = True


def test_openai_live_1_2_protocol_roundtrip():
    async def _run():
        cfg = Config(provider="openai:gpt-6.1-terra")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test-live"}):
            backend = make_backend("openai-live:gpt-live-1.2", cfg)
        assert isinstance(backend, OpenAILiveBackend)
        assert backend.url() == "wss://api.openai.com/v1/live/sessions"
        assert backend.backend_model == "gpt-6.1-terra"

        audio_b64 = base64.b64encode(b"\x01\x00\x02\x00").decode("ascii")
        ws = _FakeLiveWS(
            [
                {"type": "session.started", "session": {"id": "ls_test_123"}},
                {"type": "session.input_transcript.delta", "delta": "打开计算器"},
                {"type": "session.output_audio.delta", "delta": audio_b64},
                {
                    "type": "response.event",
                    "event": {
                        "type": "response.output_item.done",
                        "item": {
                            "type": "function_call",
                            "call_id": "call_1",
                            "name": "act",
                            "arguments": json.dumps({"lines": ['open "calc"']}),
                        },
                    },
                },
                # Duplicate call_id via arguments.done should be deduplicated
                {
                    "type": "response.event",
                    "event": {
                        "type": "response.function_call_arguments.done",
                        "call_id": "call_1",
                        "name": "act",
                        "arguments": json.dumps({"lines": ['open "calc"']}),
                    },
                },
                {"type": "session.closed", "usage": {"active_audio_seconds": 5}},
            ]
        )
        cm = _FakeConnectCM(ws)

        with patch("freefall.live.openai_live.connect", return_value=cm):
            tools = [ToolSpec("act", "run lines", {"type": "object", "properties": {}})]
            await backend.connect("You are VoxPilot", tools)
            assert backend.session_id == "ls_test_123"
            start_msg = ws.sent[0]
            assert start_msg["type"] == "session.start"
            assert start_msg["session"]["model"] == "gpt-live-1.2"
            assert start_msg["session"]["delegation"]["type"] == "responses"
            assert start_msg["session"]["delegation"]["responses"]["model"] == "gpt-6.1-terra"

            # Odd-byte PCM audio alignment test (3 bytes -> sends 2, buffers 1; next 1 byte -> sends 2)
            await backend.send_audio(b"\x01\x02\x03", 24000)
            await backend.send_audio(b"\x04", 24000)
            audio_msgs = [m for m in ws.sent if m["type"] == "session.input_audio.append"]
            assert len(audio_msgs) == 2
            assert base64.b64decode(audio_msgs[0]["audio"]) == b"\x01\x02"
            assert base64.b64decode(audio_msgs[1]["audio"]) == b"\x03\x04"

            # Frame pushes response.item.create (input_image) + session.thinking.append for active app
            frame = _make_frame(1, fg={"hwnd": 1, "app": "calc", "is_self": False})
            assert await backend.send_frame(frame) is True
            assert any(m["type"] == "response.item.create" for m in ws.sent)
            assert any(m["type"] == "session.thinking.append" and "calc" in m["content"] for m in ws.sent)

            # Text uses session.commentary.append
            await backend.send_text("任务已完成")
            assert any(m["type"] == "session.commentary.append" and m["content"] == "任务已完成" for m in ws.sent)

            # Tool result sends function_call_output + response.create
            await backend.send_tool_result("call_1", "act", {"ok": True})
            assert ws.sent[-2]["type"] == "response.item.create"
            assert ws.sent[-2]["item"]["type"] == "function_call_output"
            assert ws.sent[-1]["type"] == "response.create"

            received = [ev async for ev in backend.events()]
            kinds = [e.kind for e in received]
            assert "transcript_in" in kinds
            assert "audio_out" in kinds
            tool_calls = [e for e in received if e.kind == "tool_call"]
            assert len(tool_calls) == 1
            assert tool_calls[0].call_id == "call_1"
            assert tool_calls[0].args == {"lines": ['open "calc"']}
            assert backend.final_usage == {"active_audio_seconds": 5}

            await backend.close()
            assert any(m["type"] == "session.close" for m in ws.sent)
            assert cm.closed is True

    asyncio.run(_run())


def test_session_live_start_falls_back_from_gpt_live_to_realtime():
    async def _run():
        cfg = Config(provider="openai:gpt-6.1-terra", live_provider="gemini-live:gemini-4-live", decider="local")
        sess = Session(cfg, ws=None, host_exec=True)
        emitted = []

        async def fake_emit(kind, **data):
            emitted.append((kind, data))

        sess.emit = fake_emit

        class _FailingLiveBackend:
            name = "openai-live:gpt-live-1.2"
            model = "gpt-live-1.2"
            max_fps = 0.5
            audio_rate = 24000
            prefers_crops = False

            async def connect(self, system, tools):
                raise RuntimeError("model_not_found: gpt-live-1.2 not enabled on this org")

            async def close(self):
                pass

        class _WorkingRealtimeBackend:
            name = "openai-realtime:gpt-realtime-2.1"
            model = "gpt-realtime-2.1"
            max_fps = 0.5
            audio_rate = 24000
            prefers_crops = True

            async def connect(self, system, tools):
                pass

            async def send_audio(self, pcm, rate):
                pass

            async def send_frame(self, frame, note=""):
                return True

            async def send_text(self, text):
                pass

            async def send_tool_result(self, call_id, name, result):
                pass

            async def events(self):
                await asyncio.sleep(5)
                if False:
                    yield LiveEvent("closed")

            async def close(self):
                pass

        def fake_make_backend(spec, config, **kw):
            if spec.startswith("openai-live:"):
                return _FailingLiveBackend()
            return _WorkingRealtimeBackend()

        with patch.dict("os.environ", {"OPENAI_API_KEY": "sk-test-fallback"}, clear=False):
            with patch("freefall.live.make_backend", side_effect=fake_make_backend):
                assert sess._pick_live_provider(None) == "openai-live:gpt-live-1.2"
                await sess.live_start()
                assert sess.live is not None
                assert sess.live.backend.name == "openai-realtime:gpt-realtime-2.1"
                assert any(k == "say" and "GPT-Realtime-2.1" in d.get("text", "") for k, d in emitted)
                await sess.live_stop()

    asyncio.run(_run())


def test_live_agent_idle_cost_guard_auto_pauses():
    async def _run():
        cfg = Config(decider="local")
        sess = Session(cfg, ws=None, host_exec=True)
        emitted = []

        async def fake_emit(kind, **data):
            emitted.append((kind, data))

        sess.emit = fake_emit

        class _QuietBackend:
            name = "openai-live:gpt-live-1.2"
            model = "gpt-live-1.2"
            max_fps = 0.5
            audio_rate = 24000
            prefers_crops = False

            async def connect(self, system, tools):
                pass

            async def send_audio(self, pcm, rate):
                pass

            async def send_frame(self, frame, note=""):
                return True

            async def send_text(self, text):
                pass

            async def send_tool_result(self, call_id, name, result):
                pass

            async def events(self):
                await asyncio.sleep(5)
                if False:
                    yield LiveEvent("closed")

            async def close(self):
                pass

        resolver = Resolver(None, None, sess.ring.newest)
        agent = LiveAgent(sess, _QuietBackend(), resolver, None, idle_auto_stop_s=0.12, cost_warn_s=0.0)
        sess.live = agent
        await agent.start()
        await asyncio.sleep(0.28)
        assert sess.live is None
        assert agent.closed is True
        assert any(k == "say" and "节省您的 API 额度" in d.get("text", "") for k, d in emitted)

    asyncio.run(_run())

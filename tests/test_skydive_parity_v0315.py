"""Offline unit tests for VoxPilot v0.3.15 (All 4 Skydive Parity Directions):
1. Windows UIA foreground element tree + password exclusion + ValuePattern set_value
2. Local Privacy Auto-Mask in Capturer + High-Risk Red-Box Confirm Preview in WireGate
3. Smart Noise-Adaptive VAD (ignores silence & steady fan hum, preserves speech + hangover)
4. Windows Background UIA Execution (zero mouse hijack) + Local Routine Store & 0ms Replay
"""
from __future__ import annotations

import array
import asyncio
import json
import math
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from freefall.act import ax
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.config import Config
from freefall.live.agent import AdaptiveVAD, LiveAgent
from freefall.privacy import mask_image_rects, parse_masked_apps
from freefall.routines import RoutineStore, extract_replayable_steps
from freefall.server.dispatch import WireGate, WireSink
from freefall.server.session import Session
from freefall.types import DisplayGeometry, Frame


class _DummyWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload):
        if isinstance(payload, str):
            self.sent.append(json.loads(payload))


def _make_pcm(amplitude: int, samples: int = 2400) -> bytes:
    """Create a 100ms 24kHz PCM16LE sine wave chunk at given amplitude."""
    buf = array.array(
        "h",
        [int(amplitude * math.sin(2 * math.pi * 440 * i / 24000)) for i in range(samples)],
    )
    return buf.tobytes()


# ------------------------------------------------------------------ Direction 1
def test_uia_foreground_elements_collects_controls_and_isolates_passwords():
    class _FakeNode:
        def __init__(self, ctype, name, rect, *, is_pwd=False, value="", children=()):
            self.CurrentControlType = ctype
            self.CurrentName = name
            self.CurrentBoundingRectangle = SimpleNamespace(
                left=rect[0], top=rect[1], right=rect[0] + rect[2], bottom=rect[1] + rect[3]
            )
            self.CurrentIsPassword = is_pwd
            self.CurrentIsOffscreen = False
            self.CurrentIsEnabled = True
            self._value = value
            self._children = list(children)

        def GetCurrentPattern(self, pid):
            if pid == ax.UIA_VALUE_PATTERN_ID and self._value:
                return SimpleNamespace(CurrentValue=self._value)
            return None

    btn = _FakeNode(50000, "发送", (100, 200, 80, 32))
    edit = _FakeNode(50004, "搜索框", (100, 60, 300, 32), value="你好")
    pwd = _FakeNode(50004, "密码", (100, 120, 300, 32), is_pwd=True, value="super-secret-123")
    root = _FakeNode(50032, "测试窗口", (0, 0, 800, 600), children=[edit, pwd, btn])

    class _FakeWalker:
        def GetFirstChildElement(self, node):
            return node._children[0] if node._children else None

        def GetNextSiblingElement(self, node):
            for idx, ch in enumerate(root._children):
                if ch is node and idx + 1 < len(root._children):
                    return root._children[idx + 1]
            return None

    fake_client = SimpleNamespace(
        GetFocusedElement=lambda: root,
        ControlViewWalker=_FakeWalker(),
    )

    els, pwd_rects = ax.foreground_elements(800, 600, client=fake_client)
    titles = [e.get("title") for e in els]
    assert "搜索框" in titles
    assert "发送" in titles
    # Password field must NOT appear in prompt elements, and its secret value must never leak
    assert "密码" not in titles
    assert "super-secret-123" not in json.dumps(els)
    assert pwd_rects == [(100, 120, 300, 32)]


def test_uia_set_value_invokes_value_pattern():
    written: list[str] = []
    pat = SimpleNamespace(SetValue=lambda text: written.append(text))
    elem = ax.AXElement(role="Edit", title="Search", ref=SimpleNamespace(GetCurrentPattern=lambda pid: pat if pid == ax.UIA_VALUE_PATTERN_ID else None))
    assert ax._set_value_uia(elem, "hello world") is True
    assert written == ["hello world"]


# ------------------------------------------------------------------ Direction 2
def test_privacy_mask_and_capturer_black_out_sensitive_regions():
    white = Image.new("RGB", (200, 100), (255, 255, 255))
    masked = mask_image_rects(white, [(20, 20, 60, 20)], pad=0)
    # Inside masked region -> pure black
    assert masked.getpixel((40, 30)) == (0, 0, 0)
    # Outside masked region -> unchanged white
    assert masked.getpixel((150, 80)) == (255, 255, 255)
    assert parse_masked_apps("微信，1Password; KeePass") == ("微信", "1Password", "KeePass")

    class _FakeBackend:
        name = "fake"

        def grab(self, display, max_edge):
            return Image.new("RGB", (200, 100), (240, 240, 240))

    cap = Capturer(
        _FakeBackend(),
        DisplayGeometry(display_id=1, x=0, y=0, width_pt=200, height_pt=100, scale=1.0),
        SessionClock(),
        gate=ChangeGate(0.0, 999.0),
        mask_provider=lambda img, disp: [(10, 10, 50, 30)],
    )
    frame = cap.capture_once()
    assert frame is not None
    assert frame.meta["masked_regions"] == 1
    assert cap.stats["masked_frames"] == 1
    with Image.open(BytesIO(frame.jpeg)) as decoded:
        r, g, b = decoded.getpixel((30, 25))
        assert r < 15 and g < 15 and b < 15


def test_wiregate_ask_draws_red_preview_box_and_clears_after_decision():
    ws = _DummyWS()
    session = Session(Config(), ws, host_exec=True)
    session.cmd_id = "cmd_red_1"
    gate = WireGate(session, decider=None)

    async def _run():
        task = asyncio.create_task(gate.ask(parse_line("click 320 180"), SimpleNamespace(reason="send")))
        await asyncio.sleep(0.02)
        # Find confirm_id and resolve
        req = next(m for m in ws.sent if m["type"] == "confirm.request")
        session.resolve(req["data"]["confirm_id"], True)
        return await task

    approved = asyncio.run(_run())
    assert approved is True
    inks = [m["data"] for m in ws.sent if m["type"] == "ink.draw"]
    assert len(inks) >= 2
    assert inks[0]["shape"] == "rect"
    assert inks[0]["color"] == "#dc2626"
    assert inks[-1]["shape"] == "clear"


# ------------------------------------------------------------------ Direction 3
def test_adaptive_vad_skips_silence_and_fan_hum_while_passing_speech():
    vad = AdaptiveVAD(base_threshold=0.012, snr_ratio=2.6, hangover_s=0.5)
    silence = _make_pcm(0)
    fan_hum = _make_pcm(260)  # ~0.006 RMS steady hum
    speech = _make_pcm(4500)  # ~0.10 RMS clear speech

    assert vad.process(silence, 1.0) == (False, False)
    for i in range(15):
        should_send, active = vad.process(fan_hum, 2.0 + i * 0.1)
        assert not active
        assert not should_send

    # Speech triggers immediately
    assert vad.process(speech, 5.0) == (True, True)
    # Hangover keeps trailing 0.3s chunk so last syllable is never clipped
    assert vad.process(silence, 5.3) == (True, False)
    # After hangover expires (>0.5s), silent frames are skipped again
    assert vad.process(silence, 5.8) == (False, False)


def test_live_agent_smart_vad_skips_silent_audio_upload():
    sent_audio: list[bytes] = []

    class _FakeBackend:
        async def send_audio(self, pcm, rate):
            sent_audio.append(pcm)

    fake_s = SimpleNamespace(clock=SessionClock(), ring=SimpleNamespace(newest=lambda: None))
    agent = LiveAgent(fake_s, backend=_FakeBackend(), resolver=None, decider=None, smart_vad=True)

    async def _run():
        pump = asyncio.create_task(agent._audio())
        agent.feed_audio(_make_pcm(0))
        agent.feed_audio(_make_pcm(5000))
        await agent.audio_q.put(None)
        await pump

    asyncio.run(_run())
    assert len(sent_audio) == 1
    assert agent.metrics.audio_skipped_s > 0.0
    assert agent.metrics.audio_s > 0.0


# ------------------------------------------------------------------ Direction 4
def test_wiresink_background_mode_uses_uia_without_hijacking_mouse(monkeypatch):
    from freefall.commands import Command

    ws = _DummyWS()
    session = Session(Config(), ws, host_exec=True)
    session.consent = True
    session.modes = {"drive", "background", "guide", "dry-run"}
    session.mode = "background"
    session.cmd_id = "cmd_bg_1"
    frame = Frame(jpeg=b"", width=1000, height=800, t=session.clock.now(), seq=1)
    session.ring.push(frame)

    invoked: list[str] = []
    monkeypatch.setattr("freefall.server.dispatch.make_input_backend", lambda live=False: SimpleNamespace(post=lambda ev: (_ for _ in ()).throw(AssertionError("real mouse must not move"))))
    monkeypatch.setattr(ax, "element_chain", lambda gx, gy, depth=1: [ax.AXElement(role="Button", title="保存", ref=object())])
    monkeypatch.setattr(ax, "press", lambda el: invoked.append(el.title) or True)

    sink = WireSink(session)
    sink.live = True
    cmd = Command(
        verb="el_press",
        args={
            "el": 1,
            "table": "win_1",
            "element": {"role": "AXButton", "title": "保存", "x": 100, "y": 100, "w": 80, "h": 30},
        },
        raw="press #1",
    )

    res = asyncio.run(sink.execute(cmd, frame))
    assert res.error is None
    assert res.injected is True
    assert invoked == ["保存"]

    # If UIA press fails in background mode, return background_uia_unsupported instead of moving mouse
    monkeypatch.setattr(ax, "press", lambda el: False)
    res_fail = asyncio.run(sink.execute(cmd, frame))
    assert res_fail.error is not None
    assert "background_uia_unsupported" in res_fail.error


def test_routine_store_save_match_replay_and_delete(tmp_path: Path):
    store = RoutineStore.in_data_dir(tmp_path)
    steps = extract_replayable_steps(['open "calculator"', 'wait 300', 'type "123*456" (confirmed by user)', 'press return', 'say "done"'])
    assert steps == ['open "calculator"', "wait 300", 'type "123*456"', "press return"]

    saved = store.save("算术测试", ["算术测试", "打开计算器算一题"], steps)
    assert saved.name == "算术测试"
    assert len(store.list()) == 1

    # Matches with polite prefix / punctuation normalized
    matched = store.match("请帮我执行算术测试！")
    assert matched is not None and matched.name == "算术测试"
    store.record_run("算术测试")
    assert store.list()[0]["run_count"] == 1
    assert store.delete("算术测试") is True
    assert store.list() == []

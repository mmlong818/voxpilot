"""Regression tests for single-click vs. double-click intelligence and post-action visual verification."""
from __future__ import annotations

import asyncio
from io import BytesIO
from types import SimpleNamespace

from PIL import Image, ImageDraw

from freefall.brain.loop import Brain, BrainConfig
from freefall.brain.prompt import native_computer_system_prompt, system_prompt
from freefall.commands import parse_line
from freefall.live.agent import LIVE_PROMPT, LiveAgent
from freefall.live.resolve import Found
from freefall.capture.ring import FrameRing
from freefall.types import Frame
from freefall.verify import classify_click_expectation, verify_action_effect


def _make_jpeg(img: Image.Image) -> bytes:
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_frame(img: Image.Image, *, seq: int, t: float, app: str = "cloudmusic.exe", title: str = "网易云音乐") -> Frame:
    return Frame(
        jpeg=_make_jpeg(img),
        width=img.width,
        height=img.height,
        t=t,
        seq=seq,
        changed=True,
        meta={"fg_window": {"app": app, "title": title}},
    )


def test_classify_click_expectation_distinguishes_buttons_vs_song_rows_and_files():
    # Music player song row -> double-click
    assert (
        classify_click_expectation("第一首 晴天", app_name="cloudmusic.exe", user_intent="播放这首歌")
        == "double"
    )
    assert (
        classify_click_expectation("周杰伦 - 稻香", app_name="cloudmusic.exe", user_intent="播放稻香")
        == "double"
    )
    # Explicit buttons inside music player -> single-click (never double-click play/pause toggles!)
    assert (
        classify_click_expectation("底部播放按钮", app_name="cloudmusic.exe", user_intent="点击播放按钮")
        == "single"
    )
    assert (
        classify_click_expectation("播放全部", app_name="cloudmusic.exe", user_intent="点播放全部")
        == "single"
    )
    # Desktop / Explorer files & folders -> double-click
    assert (
        classify_click_expectation("新建文本文档.txt", app_name="explorer.exe", user_intent="打开这个文件")
        == "double"
    )
    # High-risk / irreversible buttons -> ALWAYS single-click
    assert classify_click_expectation("确认付款", app_name="explorer.exe", user_intent="付款") == "single"
    assert classify_click_expectation("发送", app_name="WeChat.exe", user_intent="发送消息") == "single"


def test_verify_action_effect_detects_selected_only_row_highlight_vs_real_playback():
    base = Image.new("RGB", (1280, 720), (24, 24, 30))
    before = _make_frame(base, seq=1, t=1.0)

    # Case 1: Clicking a song row at (480, 260) ONLY highlights that row strip (player bar unchanged!).
    row_hl = base.copy()
    draw = ImageDraw.Draw(row_hl)
    draw.rectangle((300, 246, 660, 276), fill=(110, 118, 136))
    after_selected = _make_frame(row_hl, seq=2, t=1.4)

    ver_sel = verify_action_effect(
        before,
        after_selected,
        cmd_verb="click",
        click_xy=(480, 260),
        target_desc="晴天",
        app_name="cloudmusic.exe",
        user_intent="播放晴天",
    )
    assert ver_sel.outcome == "selected_only"
    assert ver_sel.screen_changed is False
    assert ver_sel.suggest_double_click is True
    assert "DOUBLE-CLICK" in ver_sel.hint

    # Explicit button ("播放按钮") must NEVER suggest double-click even if diff is local.
    ver_btn = verify_action_effect(
        before,
        after_selected,
        cmd_verb="click",
        click_xy=(480, 260),
        target_desc="播放按钮",
        app_name="cloudmusic.exe",
        user_intent="点击播放按钮",
    )
    assert ver_btn.suggest_double_click is False

    # Case 2: Double-clicking started playback -> bottom player bar + album cover changed visibly!
    playing = row_hl.copy()
    draw2 = ImageDraw.Draw(playing)
    draw2.rectangle((0, 620, 1280, 720), fill=(210, 48, 56))
    after_playing = _make_frame(playing, seq=3, t=1.8)

    ver_ok = verify_action_effect(
        before,
        after_playing,
        cmd_verb="double",
        click_xy=(480, 260),
        target_desc="晴天",
        app_name="cloudmusic.exe",
        user_intent="播放晴天",
    )
    assert ver_ok.outcome == "verified_changed"
    assert ver_ok.screen_changed is True
    assert ver_ok.suggest_double_click is False

    # Case 3: Identical before/after in music app -> no_change + suggest_double_click=True.
    after_same = _make_frame(base.copy(), seq=4, t=2.0)
    ver_none = verify_action_effect(
        before,
        after_same,
        cmd_verb="click",
        click_xy=(480, 260),
        target_desc="晴天",
        app_name="cloudmusic.exe",
        user_intent="播放晴天",
    )
    assert ver_none.outcome == "no_change"
    assert ver_none.suggest_double_click is True


def test_live_agent_tool_act_pushes_post_action_frame_and_flags_selected_only():
    base = Image.new("RGB", (1280, 720), (20, 22, 28))
    row_hl = base.copy()
    ImageDraw.Draw(row_hl).rectangle((300, 246, 660, 276), fill=(130, 136, 150))

    ring = FrameRing()
    ring.push(_make_frame(base, seq=1, t=1.0))

    sent_frames: list[tuple[int, str]] = []

    class _FakeBackend:
        name = "openai-realtime:gpt-realtime-2.1"
        max_fps = 1.0
        audio_rate = 24000
        prefers_crops = False

        async def send_frame(self, frame: Frame, note: str = "") -> bool:
            sent_frames.append((frame.seq, note))
            return True

    class _FakeResolver:
        async def find(self, target: str, wait_s: float = 0.6):
            return Found(x=480, y=260, label=target, via="grounder", ms=10.0)

    class _FakeClock:
        def now(self) -> float:
            return 1.2

    class _FakeSession:
        def __init__(self):
            self.ring = ring
            self.clock = _FakeClock()
            self.host_exec = False
            self.mode = "drive"
            self.cfg = SimpleNamespace(data_dir="")

        def _current_app_name(self) -> str:
            return "cloudmusic.exe"

        async def live_act(self, lines: list[str]) -> list[str]:
            # Simulate clicking the song row: only the row highlight changes in frame #2.
            ring.push(_make_frame(row_hl, seq=2, t=1.4))
            return [f"ok: {lines[0]}"]

    agent = LiveAgent(
        _FakeSession(),
        _FakeBackend(),
        decider=None,
        resolver=_FakeResolver(),
    )
    agent.user_text = "播放晴天"

    res = asyncio.run(agent.tool_act(['click @"晴天"']))
    assert res["ok"] is True
    assert "verification" in res
    assert res["verification"]["outcome"] == "selected_only"
    assert res["verification"]["suggest_double_click"] is True
    # Fresh post-action screenshot #2 was pushed immediately before returning tool output!
    assert any(seq == 2 and "verify" in note.lower() for seq, note in sent_frames)


def test_brain_settle_flags_selected_only_row_highlight_instead_of_resetting_streak():
    base = Image.new("RGB", (1280, 720), (20, 22, 28))
    row_hl = base.copy()
    ImageDraw.Draw(row_hl).rectangle((300, 246, 660, 276), fill=(130, 136, 150))

    before = _make_frame(base, seq=1, t=1.0)
    after_hl = _make_frame(row_hl, seq=2, t=1.3)

    ring = FrameRing()
    ring.push(before)
    ring.push(after_hl)

    brain = Brain(
        provider=SimpleNamespace(name="fake:test"),
        decider=None,
        ring=ring,
        executor=SimpleNamespace(),
        gate=SimpleNamespace(),
        clock=SimpleNamespace(now=lambda: 1.5),
        killswitch=SimpleNamespace(stopped=False),
        config=BrainConfig(dry_run=False, app_response_timeout_s=0.1),
    )
    brain.task = "在网易云音乐播放第一首歌"
    brain._last_dispatch_t = 1.1
    brain._last_mutating_cmd = parse_line("click 480 260", width=1280, height=720)
    brain._last_mutating_before_frame = before

    asyncio.run(brain._settle())
    assert brain._stale_action_streak == 1
    assert any("selected_only" in fb and "DOUBLE-CLICK" in fb for fb in brain.feedback)


def test_prompts_include_single_vs_double_click_and_verification_rules():
    assert "SINGLE-CLICK vs DOUBLE-CLICK" in LIVE_PROMPT
    assert "VERIFY-BEFORE-REPORTING" in LIVE_PROMPT
    assert "网易云音乐" in LIVE_PROMPT
    assert "SINGLE-CLICK vs DOUBLE-CLICK" in system_prompt("pixels", platform="win32")
    assert "VERIFY BEFORE `done`" in system_prompt("pixels", platform="win32")
    assert "SINGLE-CLICK vs DOUBLE-CLICK" in native_computer_system_prompt(platform="win32")
    assert "VERIFY BEFORE FINISHING" in native_computer_system_prompt(platform="win32")

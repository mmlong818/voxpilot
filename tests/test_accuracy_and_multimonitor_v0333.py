"""Regression & feature tests for v0.3.33:
1. Click accuracy & grounding fixes (LocalDecider AX hijack, detail="original", container filtering,
   positional hints, exact pixel prompt, WebRTC Resolver wiring).
2. Simplified Chinese STT locking across Realtime WS, WebRTC, and batch STT.
3. Reliable app closing (post-WM_CLOSE verification + SC_CLOSE retry + clean taskkill escalation).
4. Adaptive capture resolution across 1080p, 2K, 4K, 21:9 ultrawide, 32:9 super-ultrawide, portrait.
5. Multi-monitor active display following, dynamic Capturer switching, mixed-DPI SetCursorPos snap,
   EnvAtlas display inventory & diff tracking, and voice/preference target_display controls.
"""
from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall.act.mapping import Mapping
from freefall.act.win32 import Win32Backend
from freefall.act.win_apps import RunningProcess, RunningWindow, close_windows_target
from freefall.brain.prompt import build_context
from freefall.capture.capturer import Capturer
from freefall.capture.displays import display_for_rect, pick_active_display
from freefall.capture.gate import adaptive_capture_size, adaptive_max_edge, classify_display_profile
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.config import Config
from freefall.decide.local import LocalDecider
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.live.resolve import Found, ProviderGrounder, Resolver, match_ax
from freefall.live.webrtc import _build_session_config
from freefall.memory import DisplayEntry, EnvAtlas, MemoryHub, diff_display_inventory, scan_local_displays
from freefall.providers.openai_responses import image_part, inputs as openai_inputs
from freefall.server.dispatch import target as dispatch_target
from freefall.server.session import Session
from freefall.act.events import OSEvent
from freefall.types import DisplayGeometry, Frame


def _make_frame(width: int = 1600, height: int = 900, display: DisplayGeometry | None = None) -> Frame:
    d = display or DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=2560.0, height_pt=1440.0, scale=1.0, is_main=True, dpi_scale=1.5)
    return Frame(
        seq=1,
        t=1.0,
        width=width,
        height=height,
        jpeg=b"\xff\xd8\xff\xd9",
        display=d,
        changed=True,
    )


# ---------------------------------------------------------------------------
# 1. Adaptive Display Profile & Screen Resolution Scaling (1080p / 2K / 4K / Ultrawide / Portrait)
# ---------------------------------------------------------------------------


def test_classify_display_profile_and_adaptive_capture_sizes():
    # 1080p: kept 1:1 native
    p1080 = classify_display_profile(1920, 1080, dpi_scale=1.0)
    assert p1080["aspect_label"] == "16:9"
    assert p1080["is_4k"] is False
    assert p1080["is_ultrawide"] is False
    assert adaptive_capture_size(1920, 1080, 1600) == (1920, 1080)

    # 2K 16:9 (2560x1440): cleanly scaled to 1920x1080 (zero blur)
    assert adaptive_capture_size(2560, 1440, 1600) == (1920, 1080)

    # 4K 16:9 (3840x2160): scaled to >= 2048px wide while respecting pixel budget
    p4k = classify_display_profile(3840, 2160, dpi_scale=1.5)
    assert p4k["is_4k"] is True
    assert p4k["aspect_label"] == "16:9"
    w4k, h4k = adaptive_capture_size(3840, 2160, 1600, dpi_scale=1.5)
    assert w4k >= 2048
    assert h4k >= 1152
    assert w4k * h4k <= 2_700_000

    # 21:9 Ultrawide (3440x1440): vertical height stays crisp (>= 1000px), not crushed to 670px
    p21 = classify_display_profile(3440, 1440, dpi_scale=1.0)
    assert p21["is_ultrawide"] is True
    assert "21:9" in str(p21["aspect_label"])
    w21, h21 = adaptive_capture_size(3440, 1440, 1600)
    assert w21 >= 2350
    assert h21 >= 980

    # 32:9 Super-Ultrawide (5120x1440): expanded width so vertical height stays readable (>= 800px)
    p32 = classify_display_profile(5120, 1440, dpi_scale=1.0)
    assert p32["is_ultrawide"] is True
    assert "32:9" in str(p32["aspect_label"])
    w32, h32 = adaptive_capture_size(5120, 1440, 1600)
    assert w32 >= 2800
    assert h32 >= 780

    # Portrait 9:16 (1080x1920): kept 1:1 native
    pvert = classify_display_profile(1080, 1920, dpi_scale=1.0)
    assert pvert["is_portrait"] is True
    assert "竖屏" in str(pvert["aspect_label"])
    assert adaptive_capture_size(1080, 1920, 1600) == (1080, 1920)

    # Small explicit base caps (<= 1280) are respected unchanged
    assert adaptive_max_edge(3840, 2160, 1280) == 1280


# ---------------------------------------------------------------------------
# 2. Multi-Monitor Resolution Following & Dynamic Capturer Switching
# ---------------------------------------------------------------------------


def test_pick_active_display_and_capturer_auto_switch():
    d1 = DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=2560.0, height_pt=1440.0, scale=1.0, is_main=True, dpi_scale=1.5, device=r"\\.\DISPLAY1")
    d2 = DisplayGeometry(display_id=2, x=2560.0, y=0.0, width_pt=3440.0, height_pt=1440.0, scale=1.0, is_main=False, dpi_scale=1.0, device=r"\\.\DISPLAY2")
    displays = [d1, d2]

    # Auto mode follows foreground window rect on secondary ultrawide monitor
    assert display_for_rect((2700, 100, 3900, 900), displays) == d2
    assert pick_active_display(0, fg_rect=(2700, 100, 3900, 900), displays=displays, cursor_pos=(100, 100)) == d2
    # Auto mode falls back to cursor when no fg_rect
    assert pick_active_display(0, fg_rect=None, displays=displays, cursor_pos=(3000, 500)) == d2
    # Pinned mode locks display regardless of fg_rect
    assert pick_active_display(1, fg_rect=(2700, 100, 3900, 900), displays=displays) == d1
    assert pick_active_display(2, fg_rect=(100, 100, 800, 600), displays=displays) == d2

    # Capturer switches dynamically and adapts resolution per display
    current_fg = {"hwnd": 100, "rect": (100, 100, 1200, 900), "is_self": False}

    class _FakeBackend:
        name = "fake"

        def __init__(self) -> None:
            self.grabs: list[tuple[int, int]] = []

        def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
            w, h = adaptive_capture_size(int(display.width_pt), int(display.height_pt), max_edge)
            self.grabs.append((display.display_id, max_edge))
            color = (30, 60, 90) if display.display_id == 1 else (180, 90, 40)
            return Image.new("RGB", (w, h), color)

    backend = _FakeBackend()
    clock = SessionClock()
    ring = FrameRing()
    cap = Capturer(
        backend,
        d1,
        clock,
        ring,
        max_edge=1600,
        fg_window_provider=lambda: dict(current_fg),
        display_resolver=lambda fg: pick_active_display(0, fg_rect=(fg or {}).get("rect"), displays=displays),
        adaptive_resolution=True,
        display_poll_s=0.1,
    )

    f1 = cap.capture_once(force_display_refresh=True)
    assert f1 is not None
    assert f1.display.display_id == 1
    assert (f1.width, f1.height) == (1920, 1080)
    assert f1.meta["dpi_scale"] == 1.5
    assert f1.meta["frame_w"] == 1920 and f1.meta["frame_h"] == 1080

    # User activates a window on the 21:9 secondary monitor
    current_fg = {"hwnd": 200, "rect": (2800, 100, 4600, 1000), "is_self": False}
    f2 = cap.refresh_display_now()
    assert f2 is not None
    assert f2.display.display_id == 2
    assert f2.width >= 2350 and f2.height >= 980
    assert cap.stats["display_switches"] == 1
    # Mapping back to global virtual desktop coordinates hits the 2nd monitor (x >= 2560)
    gx, gy = Mapping.for_frame(f2).to_global(f2.width // 2, f2.height // 2)
    assert 2560.0 <= gx <= 2560.0 + 3440.0
    assert 0.0 <= gy <= 1440.0


# ---------------------------------------------------------------------------
# 3. EnvAtlas Display Inventory, Change Diffing & MemoryHub Snapshot
# ---------------------------------------------------------------------------


def test_env_atlas_display_inventory_and_changes(tmp_path):
    d1 = DisplayGeometry(display_id=1, x=0.0, y=0.0, width_pt=3840.0, height_pt=2160.0, scale=1.0, is_main=True, dpi_scale=1.5, device=r"\\.\DISPLAY1")
    d2 = DisplayGeometry(display_id=2, x=3840.0, y=0.0, width_pt=3440.0, height_pt=1440.0, scale=1.0, is_main=False, dpi_scale=1.0, device=r"\\.\DISPLAY2")

    entries_v1 = scan_local_displays(base_max_edge=1600, displays_override=[d1])
    entries_v2 = scan_local_displays(base_max_edge=1600, displays_override=[d1, d2])
    assert len(entries_v1) == 1 and entries_v1[0].is_4k is True
    assert len(entries_v2) == 2 and entries_v2[1].is_ultrawide is True

    changes = diff_display_inventory(entries_v1, entries_v2)
    assert any("显示器数量变化：1 → 2" in c for c in changes)
    assert any("新增" in c and "3440×1440" in c for c in changes)

    atlas = EnvAtlas.in_data_dir(tmp_path)
    atlas.refresh_displays_only(displays_override=[d1])

    reloaded = EnvAtlas.in_data_dir(tmp_path)
    st1 = reloaded.stats()
    assert st1["display_count"] == 1
    assert st1["displays"][0]["width_px"] == 3840

    # Hotplug monitor 2 -> recorded in display_changes & prompt_summary
    reloaded.refresh_displays_only(displays_override=[d1, d2])
    st2 = reloaded.stats()
    assert st2["display_count"] == 2
    assert st2["display_changes"]
    summary = reloaded.prompt_summary()
    assert "Displays (2)" in summary
    assert "16:9" in summary
    assert "21:9 带鱼屏" in summary
    assert "topology reference only" in summary
    assert "3840x2160" not in summary  # Deliberately omitted so model never mixes physical px with Screenshot WxH!

    hub = MemoryHub(tmp_path)
    snap = hub.snapshot()
    assert snap["display_count"] == 2
    assert len(snap["displays"]) == 2
    assert snap["display_changes"]


# ---------------------------------------------------------------------------
# 4. Grounding Precision: LocalDecider Bypass, Container Filter, detail="original", Prompt
# ---------------------------------------------------------------------------


def test_openai_responses_uses_original_detail_for_gpt6_and_preserves_legacy_call():
    from freefall.providers.base import Message

    frame = _make_frame(1920, 1080)
    # Legacy call without model stays backward-compatible
    legacy = image_part(frame)
    assert "detail" not in legacy

    # GPT-6.1 Terra / GPT-5.4+ get detail="original" for exact pixel localization
    part_terra = image_part(frame, model="gpt-6.1-terra")
    assert part_terra["detail"] == "original"
    part_gpt54 = image_part(frame, model="gpt-5.4")
    assert part_gpt54["detail"] == "original"
    # Older models get detail="high"
    part_4o = image_part(frame, model="gpt-4o")
    assert part_4o["detail"] == "high"

    inp = openai_inputs([Message("user", "click play")], [frame], model="gpt-6.1-terra")
    img_items = [c for msg in inp for c in msg["content"] if isinstance(c, dict) and c.get("type") == "input_image"]
    assert img_items and img_items[0]["detail"] == "original"


def test_build_context_explicitly_forbids_physical_or_norm1000_coordinates(monkeypatch):
    import freefall.brain.prompt as prompt_mod

    monkeypatch.setattr(prompt_mod, "sys", SimpleNamespace(platform="win32"))
    frame = _make_frame(1600, 900)
    ctx = build_context(
        task="点击播放按钮",
        frame=frame,
        turn=1,
        max_turns=4,
        held="none",
        confirmed=[],
        feedback=[],
    )
    assert "Screenshot: 1600x900 px" in ctx
    assert "NEVER use physical coords" in ctx
    assert "do NOT normalize to 0-1000" in ctx


def test_resolver_never_uses_local_decider_to_click_electron_document_center():
    """Exact regression test for user's v0.3.32 NetEase Cloud Music `click 800 431` bug!"""
    frame = _make_frame(1600, 900)

    # NetEase Cloud Music CEF window only exposes a full-window AXDocument container to UIA
    async def ax_query():
        return [
            {"role": "AXDocument", "title": "网易云音乐", "x": 160, "y": 50, "w": 1280, "h": 762},
        ]

    grounder_calls: list[str] = []

    class _FakeGrounder:
        name = "openai:gpt-6.1-terra"

        async def locate(self, target: str, f: Frame) -> tuple[int, int] | None:
            grounder_calls.append(target)
            return (801, 845)  # Real bottom play button pixel

    # Even when LocalDecider is passed (as desktop --decider local does), Resolver MUST ignore it
    # and ignore AXDocument containers, falling through to the real vision grounder!
    resolver = Resolver(ax_query, _FakeGrounder(), lambda: frame, chooser=LocalDecider())
    assert resolver.chooser is None

    found = asyncio.run(resolver.find("底部红色播放按钮"))
    assert found is not None
    assert found.via.startswith("grounder:")
    assert (found.x, found.y) == (801, 845)
    assert grounder_calls == ["底部红色播放按钮"]


def test_match_ax_positional_hint_and_chinese_suffix_stripping():
    candidates = [
        {"role": "AXButton", "title": "播放全部", "x": 700, "y": 240, "w": 100, "h": 34},
        {"role": "AXButton", "title": "播放", "x": 760, "y": 820, "w": 44, "h": 44},
        {"role": "AXDocument", "title": "播放列表", "x": 100, "y": 100, "w": 1400, "h": 760},
    ]
    top_hit = match_ax("上面的播放全部按钮", candidates)
    assert top_hit is not None
    assert top_hit[0]["title"] == "播放全部"
    assert top_hit[0]["y"] == 240

    bottom_hit = match_ax("底部播放按钮", candidates)
    assert bottom_hit is not None
    assert bottom_hit[0]["y"] == 820

    # Role-only generic description without matching text must NOT blindly click a random button
    assert match_ax("按钮", candidates) is None


# ---------------------------------------------------------------------------
# 5. Simplified Chinese STT Locking (Realtime WS + WebRTC)
# ---------------------------------------------------------------------------


def test_simplified_chinese_transcription_config_in_realtime_and_webrtc():
    rt = OpenAIRealtimeBackend("gpt-realtime-2.1", api_key="test-key")
    payload = rt.session_update("test instructions", [])
    tr = payload["session"]["audio"]["input"]["transcription"]
    assert tr["language"] == "zh"
    assert "简体中文" in tr["prompt"]
    assert "打开计算器" not in tr["prompt"]

    rtc_cfg = _build_session_config(model="gpt-realtime-2.1", instructions="test instructions")
    rtc_tr = rtc_cfg["audio"]["input"]["transcription"]
    assert rtc_tr["language"] == "zh"
    assert "简体中文" in rtc_tr["prompt"]
    assert "打开计算器" not in rtc_tr["prompt"]


# ---------------------------------------------------------------------------
# 6. Reliable App Closing (NetEase Cloud Music Stubborn WM_CLOSE Escalation)
# ---------------------------------------------------------------------------


def test_close_windows_target_verifies_wm_close_and_escalates_stubborn_app():
    netease_win = RunningWindow(hwnd=4242, pid=9001, exe_name="cloudmusic.exe", title="网易云音乐", visible=True)
    netease_proc = RunningProcess(pid=9001, exe_name="cloudmusic.exe")

    # Case A: Normal app closes after WM_CLOSE -> no SC_CLOSE, no taskkill
    wm_calls: list[int] = []
    sc_calls: list[int] = []
    kill_calls: list[tuple[str, bool]] = []
    err, msg = close_windows_target(
        "网易云音乐",
        window_lister=lambda: [netease_win],
        process_lister=lambda: [netease_proc],
        wm_closer=lambda h: (wm_calls.append(h) or True),
        sc_closer=lambda h: (sc_calls.append(h) or True),
        window_alive_checker=lambda h: False,
        process_killer=lambda exe, force: (kill_calls.append((exe, force)) or True),
        grace_s=0.0,
    )
    assert err is None
    assert "已关闭" in msg
    assert wm_calls == [4242]
    assert sc_calls == []
    assert kill_calls == []

    # Case B: Stubborn CEF app ignores WM_CLOSE & SC_CLOSE -> escalates cleanly to taskkill
    wm_calls.clear()
    sc_calls.clear()
    kill_calls.clear()
    err2, msg2 = close_windows_target(
        "网易云音乐",
        window_lister=lambda: [netease_win],
        process_lister=lambda: [netease_proc],
        wm_closer=lambda h: (wm_calls.append(h) or True),
        sc_closer=lambda h: (sc_calls.append(h) or True),
        window_alive_checker=lambda h: True,  # still open!
        process_killer=lambda exe, force: (kill_calls.append((exe, force)) or True),
        grace_s=0.0,
    )
    assert err2 is None
    assert "安全结束进程" in msg2
    assert wm_calls == [4242]
    assert sc_calls == [4242]
    assert kill_calls and kill_calls[0][0] == "cloudmusic.exe"


# ---------------------------------------------------------------------------
# 7. Mixed-DPI Multi-Monitor Cursor Snap Correction in Win32Backend
# ---------------------------------------------------------------------------


def test_win32_verify_cursor_arrived_snaps_mixed_dpi_offset():
    class _MixedDpiUser32:
        def __init__(self) -> None:
            self.pos = [3100, 740]  # Initial SendInput jumped off due to 150% -> 100% mixed DPI
            self.set_cursor_calls: list[tuple[int, int]] = []
            self.send_input_calls = 0

        def GetSystemMetrics(self, idx: int) -> int:
            # 2560x1440 + 3440x1440 = 6000x1440 virtual desktop
            return {76: 0, 77: 0, 78: 6000, 79: 1440}.get(idx, 0)

        def SendInput(self, n: int, arr, size: int) -> int:
            self.send_input_calls += 1
            return n

        def GetCursorPos(self, pt_ref) -> int:
            pt = ctypes.cast(pt_ref, ctypes.POINTER(wintypes.POINT)).contents
            pt.x, pt.y = self.pos[0], self.pos[1]
            return 1

        def SetCursorPos(self, x: int, y: int) -> int:
            self.set_cursor_calls.append((x, y))
            self.pos = [x, y]
            return 1

    fake = _MixedDpiUser32()
    backend = Win32Backend(user32=fake, verify_delivery=True)
    backend.post(OSEvent("mouse_move", x=3500.0, y=620.0))
    assert fake.set_cursor_calls == [(3500, 620)]
    assert fake.pos == [3500, 620]
    assert fake.send_input_calls >= 2


# ---------------------------------------------------------------------------
# 8. Session Wire Target Metadata, WebRTC Resolver Wiring & Voice Display Switch
# ---------------------------------------------------------------------------


def test_dispatch_target_preserves_wire_schema_with_display_id():
    from freefall.commands import parse_line

    frame = _make_frame(2400, 1005, DisplayGeometry(display_id=2, x=2560.0, y=0.0, width_pt=3440.0, height_pt=1440.0, scale=1.0, is_main=False, dpi_scale=1.25))
    cmd = parse_line("click 1200 500", width=2400, height=1005)
    t = dispatch_target(cmd, frame)
    assert t == {"x": 1200, "y": 500, "display": 2}


def test_session_webrtc_tool_call_and_voice_display_switching(tmp_path):
    import json

    events: list[tuple[str, dict]] = []

    class _FakeWS:
        async def send(self, raw: str) -> None:
            msg = json.loads(raw)
            events.append((msg["type"], msg["data"]))

    cfg = Config(data_dir=tmp_path, decider="local", provider="fake")
    sess = Session(cfg, _FakeWS(), host_exec=True)
    frame = _make_frame(1920, 1080)
    sess.ring.push(frame)

    # Inject a deterministic resolver for WebRTC tool_call tests
    class _StubResolver:
        async def find(self, target: str, wait_s: float = 0.6) -> Found | None:
            return Found(x=960, y=540, label=target, via="grounder:stub", ms=12.0)

    sess._webrtc_resolver = _StubResolver()
    acted: list[list[str]] = []

    async def _fake_live_act(lines):
        acted.append(list(lines))
        return ["ok"]

    sess.live_act = _fake_live_act

    async def _run():
        # 1. WebRTC find tool resolves target and emits ink.draw with frame_w/frame_h
        await sess.handle_live_tool_call({"call_id": "c1", "name": "find", "args": {"target": "播放按钮"}})
        # 2. WebRTC act tool resolves @"..." via Resolver and dispatches pixel coordinates
        await sess.handle_live_tool_call({"call_id": "c2", "name": "act", "args": {"lines": ['click @"播放全部"']}})
        # 3. Voice display switch commands update target_display cleanly
        await sess.start("切到副屏")
        assert sess.target_display == 2
        await sess.start("切回主屏")
        assert sess.target_display == 1
        await sess.start("自动跟随屏幕")
        assert sess.target_display == 0

    asyncio.run(_run())

    ink_events = [d for ev, d in events if ev == "ink.draw"]
    assert ink_events and ink_events[0]["params"]["frame_w"] == 1920
    assert acted == [["click 960 540"]]
    tool_results = [d for ev, d in events if ev == "live.tool.result"]
    assert len(tool_results) == 2
    assert tool_results[0]["result"]["found"] is True
    assert tool_results[1]["result"]["ok"] is True
    pref_events = [d for ev, d in events if ev == "session.preferences.updated"]
    assert len(pref_events) == 3
    assert pref_events[-1]["target_display"] == 0

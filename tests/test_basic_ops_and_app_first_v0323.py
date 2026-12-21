"""Offline regression tests for VoxPilot v0.3.23:
1. Single default browser resolution (never opening Chrome + Edge together) & same_app matching.
2. App-List-First, Web-Second resolution (local app prioritized over web version).
3. Bulletproof foundational operations (scroll, type, select, copy/paste, refresh, top/bottom)
   across Instant 0ms, commands.py, Win32Backend, WireSink/dispatch, and LiveAgent.
"""
from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall import instant
from freefall.act.events import OSEvent
from freefall.act.win32 import MOUSEEVENTF_MOVE, MOUSEEVENTF_WHEEL, Win32Backend
from freefall.app_catalog import AppCatalog, AppEntry
from freefall.brain.loop import same_app
from freefall.commands import Command, parse_line
from freefall.config import Config
from freefall.live.agent import LiveAgent
from freefall.server.dispatch import stale, window_drifted
from freefall.server.session import Session
from freefall.types import DisplayGeometry, Frame


def _make_jpeg(color: tuple[int, int, int], size: tuple[int, int] = (1280, 720)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _make_frame(color: tuple[int, int, int], seq: int = 1, fg_window: dict | None = None) -> Frame:
    return Frame(
        seq=seq,
        t=float(seq),
        jpeg=_make_jpeg(color),
        width=1280,
        height=720,
        display=DisplayGeometry(display_id=1, x=0, y=0, width_pt=1280, height_pt=720, scale=1.0),
        meta={"fg_window": fg_window} if fg_window else {},
    )


def _catalog_with_entries(tmp_path: Path, entries: list[AppEntry]) -> AppCatalog:
    return AppCatalog(tmp_path / "app_catalog.json", entries=entries)


# ---------------------------------------------------------------------------
# 1. Single default browser & same_app (no dual Chrome+Edge launch)
# ---------------------------------------------------------------------------


_EDGE_DEFAULT = ("Microsoft Edge", ("msedge", "edge", "microsoft edge"))
_CHROME_DEFAULT = ("Google Chrome", ("chrome", "google chrome"))


def test_generic_browser_resolves_only_to_windows_default_browser(tmp_path, monkeypatch):
    edge = AppEntry("Microsoft Edge", "msedge.exe", "exe", ("Edge", "msedge", "微软浏览器"))
    chrome = AppEntry("Google Chrome", "chrome.exe", "exe", ("Chrome", "chrome", "谷歌浏览器"))
    cat = _catalog_with_entries(tmp_path, [chrome, edge])

    # Default browser = Edge -> generic "浏览器" resolves ONLY to Edge
    monkeypatch.setattr("freefall.app_catalog.detect_windows_default_browser", lambda: _EDGE_DEFAULT)
    resolved_edge = cat.resolve("浏览器")
    assert resolved_edge is not None
    assert resolved_edge.name == "Microsoft Edge"
    hint_edge = cat.request_resolution_hint("打开浏览器")
    assert hint_edge is not None
    assert "Microsoft Edge" in hint_edge
    assert "NEVER launch Google Chrome and Microsoft Edge together" in hint_edge

    # Default browser = Chrome -> generic "浏览器" resolves ONLY to Chrome
    monkeypatch.setattr("freefall.app_catalog.detect_windows_default_browser", lambda: _CHROME_DEFAULT)
    resolved_chrome = cat.resolve("浏览器")
    assert resolved_chrome is not None
    assert resolved_chrome.name == "Google Chrome"
    hint_chrome = cat.request_resolution_hint("帮我打开浏览器")
    assert hint_chrome is not None
    assert "Google Chrome" in hint_chrome


def test_same_app_matches_generic_browser_and_chinese_names():
    assert same_app("浏览器", "msedge")
    assert same_app("浏览器", "chrome")
    assert same_app("浏览器", "firefox")
    assert same_app("Microsoft Edge", "msedge")
    assert same_app("Google Chrome", "chrome")
    assert same_app("计算器", "CalculatorApp")
    assert same_app("记事本", "notepad")
    assert same_app("微信", "WeChat")
    assert same_app("邮箱", "outlook")
    assert same_app("邮箱", "foxmail")
    assert not same_app("Google Chrome", "msedge")


# ---------------------------------------------------------------------------
# 2. App-List-First, Web-Second resolution
# ---------------------------------------------------------------------------


def test_app_list_first_mail_prefers_local_client_when_installed(tmp_path, monkeypatch):
    edge = AppEntry("Microsoft Edge", "msedge.exe", "exe", ("Edge", "msedge"))
    foxmail = AppEntry("Foxmail", r"C:\Foxmail\Foxmail.exe", "exe", ("Foxmail", "邮箱"))
    cat = _catalog_with_entries(tmp_path, [edge, foxmail])
    monkeypatch.setattr("freefall.app_catalog.detect_windows_default_browser", lambda: _EDGE_DEFAULT)

    resolved = cat.resolve("邮箱")
    assert resolved is not None
    assert resolved.name == "Foxmail"

    hint = cat.request_resolution_hint("打开网页的邮件")
    assert hint is not None
    assert "Foxmail" in hint
    assert "Prefer launching local app first" in hint


def test_app_list_first_mail_falls_back_to_single_default_browser_when_missing(tmp_path, monkeypatch):
    edge = AppEntry("Microsoft Edge", "msedge.exe", "exe", ("Edge", "msedge"))
    chrome = AppEntry("Google Chrome", "chrome.exe", "exe", ("Chrome", "chrome"))
    cat = _catalog_with_entries(tmp_path, [chrome, edge])
    monkeypatch.setattr("freefall.app_catalog.detect_windows_default_browser", lambda: _EDGE_DEFAULT)

    assert cat.resolve("邮箱") is None
    hint = cat.request_resolution_hint("打开邮箱")
    assert hint is not None
    assert "NO local 邮箱/邮件 app is installed" in hint
    assert 'open "Microsoft Edge"' in hint
    assert "NEVER launch two browsers" in hint


def test_session_can_open_locally_gates_instant_open(tmp_path, monkeypatch):
    edge = AppEntry("Microsoft Edge", "msedge.exe", "exe", ("Edge", "msedge"))
    cat_no_mail = _catalog_with_entries(tmp_path, [edge])
    monkeypatch.setattr("freefall.app_catalog.get_app_catalog", lambda data_dir=None: cat_no_mail)
    monkeypatch.setattr("freefall.app_catalog.detect_windows_default_browser", lambda: _EDGE_DEFAULT)

    cfg = Config(data_dir=tmp_path, provider="openai:gpt-6.1-terra")
    sess = Session(cfg, host_exec=True)
    assert sess._can_open_locally("浏览器") is True
    assert sess._can_open_locally("计算器") is True
    assert sess._can_open_locally("https://mail.qq.com") is True
    assert sess._can_open_locally("邮箱") is False

    # Now add a local Outlook client -> _can_open_locally("邮箱") becomes True!
    outlook = AppEntry("Outlook", "olk.exe", "exe", ("Outlook", "olk"))
    cat_with_mail = _catalog_with_entries(tmp_path, [edge, outlook])
    monkeypatch.setattr("freefall.app_catalog.get_app_catalog", lambda data_dir=None: cat_with_mail)
    assert sess._can_open_locally("邮箱") is True


def test_instant_never_blindly_opens_web_app_phrases():
    assert instant.match("打开网页版邮箱") is None
    assert instant.match("打开网页的邮件") is None
    assert instant.match("打开网页版微信") is None


# ---------------------------------------------------------------------------
# 3. Foundational basic operations (scroll, input, select, refresh, etc.)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "utterance,expected_kind,expected_substr",
    [
        ("在网站内向下翻", "scroll", "scroll 640 360 0 360"),
        ("在网页里向下滚动", "scroll", "scroll 640 360 0 360"),
        ("在页面里往上翻一下", "scroll", "scroll 640 360 0 -360"),
        ("向下翻", "scroll", "scroll 640 360 0 360"),
        ("向下滚动", "scroll", "scroll 640 360 0 360"),
        ("往右滚动", "scroll", "scroll 640 360 360 0"),
        ("下一页", "press", "press pagedown"),
        ("往下翻一页", "press", "press pagedown"),
        ("上一页", "press", "press pageup"),
        ("回到顶部", "press", "press control+home"),
        ("滚到底部", "press", "press control+end"),
        ("刷新一下", "press", "press control+r"),
        ("刷新网页", "press", "press control+r"),
        ("全选", "press", "press control+a"),
        ("复制", "press", "press control+c"),
        ("粘贴", "press", "press control+v"),
        ("剪切", "press", "press control+x"),
        ("重做", "press", "press control+y"),
        ("关闭标签页", "press", "press control+w"),
        ("输入 hello world", "type", 'type "hello world"'),
    ],
)
def test_instant_covers_all_core_basic_operations(utterance, expected_kind, expected_substr, monkeypatch):
    monkeypatch.setattr(instant.sys, "platform", "win32")
    intent = instant.match(utterance)
    assert intent is not None, f"expected instant match for {utterance!r}"
    assert intent.kind == expected_kind
    lines = instant.plan(intent, 1280, 720, pointer=None)
    assert lines, f"expected planned lines for {utterance!r}"
    assert expected_substr in lines[0]


def test_instant_multi_step_basic_combos(monkeypatch):
    monkeypatch.setattr(instant.sys, "platform", "win32")
    for phrase, expected_len in [
        ("全选复制", 2),
        ("全选删除", 2),
        ("清空输入框", 2),
        ("输入 hello world 并回车", 2),
    ]:
        intent = instant.match(phrase)
        assert intent is not None, f"missing multi intent for {phrase!r}"
        assert intent.kind == "multi"
        lines = instant.plan(intent, 1280, 720)
        assert len(lines) == expected_len
        if phrase.startswith("输入"):
            assert lines[0] == 'type "hello world"'
            assert lines[1] == "press return"


def test_commands_parse_line_supports_scroll_shorthands():
    c1 = parse_line("scroll down", width=1280, height=720)
    assert isinstance(c1, Command) and c1.verb == "scroll"
    assert c1.args == {"x": 640, "y": 360, "dx": 0, "dy": 360}

    c2 = parse_line("scroll up 5", width=1280, height=720)
    assert isinstance(c2, Command) and c2.verb == "scroll"
    assert c2.args == {"x": 640, "y": 360, "dx": 0, "dy": -600}

    c3 = parse_line("scroll 0 400", width=1280, height=720)
    assert isinstance(c3, Command) and c3.verb == "scroll"
    assert c3.args == {"x": 640, "y": 360, "dx": 0, "dy": 400}

    c4 = parse_line("scroll 500 300 0 240", width=1280, height=720)
    assert isinstance(c4, Command) and c4.verb == "scroll"
    assert c4.args == {"x": 500, "y": 300, "dx": 0, "dy": 240}


def test_win32_backend_scroll_restores_focus_moves_separately_and_chunks_wheel(monkeypatch):
    monkeypatch.setattr("freefall.act.win32.time.sleep", lambda _s: None)
    dispatched: list[list] = []
    focused_hwnds: list[int] = []

    class FakeUser32:
        def GetSystemMetrics(self, idx: int) -> int:
            return {76: 0, 77: 0, 78: 1920, 79: 1080}.get(idx, 0)

        def GetForegroundWindow(self) -> int:
            return 100  # VoxPilot floating bar

        def GetWindow(self, hwnd: int, cmd: int) -> int:
            return 200 if hwnd == 100 else 0

        def IsWindowVisible(self, hwnd: int) -> bool:
            return True

        def IsIconic(self, hwnd: int) -> bool:
            return False

        def GetWindowTextLengthW(self, hwnd: int) -> int:
            return len("VoxPilot" if hwnd == 100 else "Edge")

        def GetWindowTextW(self, hwnd: int, buf, n: int) -> int:
            buf.value = "VoxPilot" if hwnd == 100 else "Edge"
            return len(buf.value)

        def SetForegroundWindow(self, hwnd: int) -> bool:
            focused_hwnds.append(hwnd)
            return True

        def SendInput(self, count: int, arr, size: int) -> int:
            dispatched.append([arr[i] for i in range(count)])
            return count

    backend = Win32Backend(user32=FakeUser32(), char_delay_s=0.001)
    backend.post(OSEvent("scroll", x=640.0, y=360.0, dx=0, dy=-9))

    # 1. Focus returned from VoxPilot pill (100) to underlying Edge window (200).
    assert focused_hwnds == [200]
    # 2. Move dispatched separately first, followed by 3 smooth wheel chunks (-3, -3, -3).
    assert len(dispatched) == 4
    assert dispatched[0][0].mi.dwFlags & MOUSEEVENTF_MOVE
    for chunk in dispatched[1:]:
        assert len(chunk) == 1
        assert chunk[0].mi.dwFlags == MOUSEEVENTF_WHEEL


def test_live_agent_resolve_line_handles_all_scroll_forms():
    frame = _make_frame((255, 255, 255))

    class FakeRing:
        def newest(self):
            return frame

    class FakeResolver:
        async def find(self, desc: str, wait_s: float = 0.6):
            return None  # Simulate page body not existing as a named button

    session = SimpleNamespace(ring=FakeRing(), clock=SimpleNamespace(now=lambda: 1.0))
    agent = LiveAgent(session, backend=SimpleNamespace(), resolver=FakeResolver(), decider=SimpleNamespace())

    # 1. Shorthand `scroll down`
    line, err = asyncio.run(agent._resolve_line("scroll down"))
    assert err is None
    assert line == "scroll 640 360 0 360"

    # 2. Old prompt style `scroll @"webpage" 0 5` when Resolver finds nothing -> center + scaled notch!
    line2, err2 = asyncio.run(agent._resolve_line('scroll @"webpage" 0 5'))
    assert err2 is None
    assert line2 == "scroll 640 360 0 600"

    # 3. Raw coordinates for scroll -> allowed (never blocked by POINTER ref rule)
    line3, err3 = asyncio.run(agent._resolve_line("scroll 500 300 0 360"))
    assert err3 is None
    assert line3 == "scroll 500 300 0 360"

    # 4. Raw click without ref is STILL blocked (safety preserved!)
    line4, err4 = asyncio.run(agent._resolve_line("click 500 300"))
    assert line4 is None and err4 is not None


def test_dispatch_stale_and_window_drift_do_not_falsely_block_scroll():
    f1 = _make_frame((20, 20, 20), seq=1)
    f2 = _make_frame((240, 240, 240), seq=2)
    scroll_cmd = parse_line("scroll 640 360 0 360", width=1280, height=720)
    click_cmd = parse_line("click 640 360", width=1280, height=720)

    # Animated webpage pixel change must NOT reject scroll, while still protecting clicks.
    assert stale(scroll_cmd, f1, f2, now=5.0) is False
    assert stale(click_cmd, f1, f2, now=5.0) is True

    # Minor window geometry move/resize: allowed for scroll/press/type, caught for clicks/drags.
    before = {"hwnd": 10, "app": "msedge", "title": "Home", "rect": [0, 0, 1280, 720], "is_self": False}
    resized = {"hwnd": 10, "app": "msedge", "title": "Home", "rect": [0, 0, 1400, 800], "is_self": False}
    other_app = {"hwnd": 20, "app": "notepad", "title": "Note", "rect": [0, 0, 800, 600], "is_self": False}

    assert window_drifted(before, resized, check_geometry=False) is None
    assert window_drifted(before, resized, check_geometry=True) is not None
    # Switching foreground app is ALWAYS caught even with check_geometry=False!
    assert window_drifted(before, other_app, check_geometry=False) is not None

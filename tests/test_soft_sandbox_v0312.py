"""Offline unit tests for VoxPilot v0.3.12 Soft-Sandbox (App Cage + Clean Browser Profile)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from freefall.act.executor import ExecResult
from freefall.commands import parse_line
from freefall.config import Config
from freefall.safety.sandbox import (
    CLEAN_BROWSER_ALIASES,
    app_matches_cage,
    is_browser_cage,
    reset_clean_browser_profile,
)
from freefall.server.dispatch import WireSink
from freefall.server.session import Session
from freefall.types import Frame


class _DummyWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload):
        if isinstance(payload, str):
            self.sent.append(json.loads(payload))


def _make_frame(seq: int = 1, ts: float = 100.0) -> Frame:
    return Frame(
        jpeg=b"",
        width=1920,
        height=1080,
        t=ts,
        seq=seq,
    )


def _make_host_session(allowed_app: str = "", frontmost_app: str = "") -> tuple[Session, _DummyWS]:
    ws = _DummyWS()
    cfg = Config()
    session = Session(cfg, ws, host_exec=True)
    session.consent = True
    session.modes = {"drive", "guide", "dry-run"}
    session.mode = "drive"
    session.allowed_app = allowed_app
    session.cmd_id = "cmd_test_1"
    if frontmost_app:
        session.state["frontmost_app"] = frontmost_app
    frame = _make_frame(seq=1, ts=session.clock.now())
    session.ring.push(frame)
    return session, ws


def test_app_matches_cage_bilingual_aliases_and_rejections():
    # Empty cage allows everything
    assert app_matches_cage("", "WeChat")
    assert app_matches_cage("   ", "msedge.exe")

    # Bilingual & executable suffix matching
    assert app_matches_cage("Edge", "msedge.exe")
    assert app_matches_cage("微软浏览器", "Microsoft Edge")
    assert app_matches_cage("Chrome", "chrome.exe")
    assert app_matches_cage("谷歌浏览器", "Google Chrome")
    assert app_matches_cage("计算器", "CalculatorApp.exe")
    assert app_matches_cage("记事本", "notepad.exe")
    assert app_matches_cage("微信", "WeChat.exe")

    # Cross-app mismatches MUST be rejected
    assert not app_matches_cage("Edge", "WeChat")
    assert not app_matches_cage("Edge", "notepad.exe")
    assert not app_matches_cage("记事本", "explorer.exe")
    assert not app_matches_cage("计算器", "msedge.exe")
    assert not app_matches_cage("Edge", "")
    assert not app_matches_cage("Edge", None)


def test_is_browser_cage_classification():
    for name in ("Edge", "msedge.exe", "Chrome", "谷歌浏览器", "微软浏览器", "干净浏览器", "Firefox"):
        assert is_browser_cage(name), f"expected browser cage for {name!r}"
    for name in ("", "记事本", "notepad", "计算器", "WeChat", "Explorer"):
        assert not is_browser_cage(name), f"did not expect browser cage for {name!r}"
    assert "干净浏览器" in CLEAN_BROWSER_ALIASES
    assert "clean browser" in CLEAN_BROWSER_ALIASES


def test_reset_clean_browser_profile_removes_isolated_dir(tmp_path: Path, monkeypatch):
    fake_profile = tmp_path / "CleanBrowserProfile"
    (fake_profile / "Default").mkdir(parents=True)
    (fake_profile / "Default" / "Cookies").write_bytes(b"cookie-data")

    monkeypatch.setattr("freefall.safety.sandbox.clean_browser_profile_dir", lambda: fake_profile)
    assert fake_profile.exists()
    assert reset_clean_browser_profile() is True
    assert not fake_profile.exists()
    # Second reset when directory is already absent still succeeds
    assert reset_clean_browser_profile() is True


def test_session_preferences_allowed_app_validation():
    ws = _DummyWS()
    session = Session(Config(), ws, host_exec=True)
    assert session.preferences_dict()["allowed_app"] == ""

    session.apply_preferences({"allowed_app": "  记事本  "})
    assert session.allowed_app == "记事本"
    assert session.preferences_dict()["allowed_app"] == "记事本"

    session.apply_preferences({"allowed_app": None})
    assert session.allowed_app == ""

    with pytest.raises(ValueError, match="allowed_app"):
        session.apply_preferences({"allowed_app": 123})

    with pytest.raises(ValueError, match="allowed_app"):
        session.apply_preferences({"allowed_app": "Edge\nWeChat"})


def _make_offline_sink(session: Session, monkeypatch) -> WireSink:
    from freefall.act.backend import DryRunBackend

    monkeypatch.setattr("freefall.server.dispatch.make_input_backend", lambda live=False: DryRunBackend())
    sink = WireSink(session)
    sink.live = False
    return sink


def test_wiresink_app_cage_blocks_and_allows_mutating_inputs(monkeypatch):
    # 1. Caged to Edge while foreground is WeChat -> click blocked with Chinese say notice
    session, ws = _make_host_session(allowed_app="Edge", frontmost_app="WeChat")
    sink = _make_offline_sink(session, monkeypatch)
    frame = session.ring.newest()
    click_cmd = parse_line("click 500 500")

    res = asyncio.run(sink.execute(click_cmd, frame))
    assert res.error is not None
    assert "app_cage_blocked" in res.error
    say_msgs = [m["data"]["text"] for m in ws.sent if m["type"] == "say"]
    assert any("软沙箱已拦截" in text and "WeChat" in text and "Edge" in text for text in say_msgs)
    assert not any(m["type"] == "computer.commands" for m in ws.sent)

    # 2. Caged to Edge while foreground is msedge -> click allowed
    session_ok, ws_ok = _make_host_session(allowed_app="Edge", frontmost_app="msedge")
    sink_ok = _make_offline_sink(session_ok, monkeypatch)
    res_ok = asyncio.run(sink_ok.execute(click_cmd, session_ok.ring.newest()))
    assert res_ok.error is None
    assert any(m["type"] == "computer.commands" for m in ws_ok.sent)


def test_wiresink_app_cage_open_rules(monkeypatch):
    # Caged to Edge: opening WeChat is blocked
    session, ws = _make_host_session(allowed_app="Edge", frontmost_app="msedge")
    sink = _make_offline_sink(session, monkeypatch)
    frame = session.ring.newest()

    blocked_open = asyncio.run(sink.execute(parse_line('open "微信"'), frame))
    assert blocked_open.error is not None
    assert "app_cage_blocked" in blocked_open.error
    assert any(m["type"] == "say" and "软沙箱已拦截" in m["data"]["text"] for m in ws.sent)

    # Caged to Edge: opening an https URL is allowed
    ws.sent.clear()
    allowed_url = asyncio.run(sink.execute(parse_line('open "https://example.com"'), frame))
    assert allowed_url.error is None
    assert any(m["type"] == "computer.commands" for m in ws.sent)

    # Caged to Chrome: opening "干净浏览器" is allowed
    session_chrome, ws_chrome = _make_host_session(allowed_app="Chrome", frontmost_app="chrome")
    sink_chrome = _make_offline_sink(session_chrome, monkeypatch)
    allowed_clean = asyncio.run(
        sink_chrome.execute(parse_line('open "干净浏览器"'), session_chrome.ring.newest())
    )
    assert allowed_clean.error is None
    assert any(m["type"] == "computer.commands" for m in ws_chrome.sent)

    # Caged to Notepad: opening an https URL is blocked
    session_np, ws_np = _make_host_session(allowed_app="记事本", frontmost_app="notepad")
    sink_np = _make_offline_sink(session_np, monkeypatch)
    blocked_url = asyncio.run(
        sink_np.execute(parse_line('open "https://example.com"'), session_np.ring.newest())
    )
    assert blocked_url.error is not None
    assert "app_cage_blocked" in blocked_url.error

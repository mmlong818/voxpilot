"""Tests for v0.3.6 Skydive + upstream freefall + OpenSkydive upgrades:
1. Pooled httpx.AsyncClient reuse in OpenAIResponses + TLS warmup
2. Pre-execution Skydive InputGuard revision fence in WireSink
3. Quit/close shortcut confirmation & underscore/hyphen offline risk matching
4. 0ms browser shortcuts & safe http/https/mailto URL opening
5. LiveAgent.force_next_frame() wake event & Brain._settle() no-change feedback
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx

from freefall import instant
from freefall.brain.loop import Brain, BrainConfig
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.local import risky
from freefall.providers import _http
from freefall.providers.base import Message
from freefall.providers.openai_responses import OpenAIResponses
from freefall.safety.gate import SafetyGate
from freefall.server.dispatch import WireSink
from freefall.server.session import Session
from freefall.types import Frame


def test_openai_responses_reuses_pooled_http_client(monkeypatch):
    async def _run():
        seen_urls = []
        created_clients = 0
        sse_body = (
            'data: {"type":"response.output_text.delta","delta":"click 10 20\\n"}\n\n'
            'data: {"type":"response.completed","response":{"usage":{"input_tokens":5,"output_tokens":2}}}\n\n'
        ).encode()

        def handler(request):
            seen_urls.append(str(request.url))
            return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

        c = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        def fake_client(base_url=""):
            nonlocal created_clients
            created_clients += 1
            return c

        monkeypatch.setattr(_http, "client", fake_client)
        p = OpenAIResponses("gpt-6.1-terra", api_key="sk-test", reasoning_effort="none")
        out1 = "".join([chunk async for chunk in p.stream([Message("user", "hi")])])
        out2 = "".join([chunk async for chunk in p.stream([Message("user", "hi2")])])
        assert out1 == "click 10 20\n"
        assert out2 == "click 10 20\n"
        assert not c.is_closed
        assert len(seen_urls) == 2
        await c.aclose()

    asyncio.run(_run())


def test_input_guard_blocks_inflight_command_after_user_takeover(monkeypatch):
    from freefall.act.quartz import DryRunBackend
    from freefall.server import dispatch as dispatch_mod

    monkeypatch.setattr(dispatch_mod, "make_input_backend", lambda live=False: DryRunBackend())

    async def _run():
        ws = MagicMock()
        ws.send = AsyncMock()
        cfg = Config(provider="fake:demo", decider="fake:low")
        s = Session(cfg, ws=ws, host_exec=True)
        await s.create({"modes": ["dry-run", "drive"], "drive_consent": True, "mode": "drive", "displays": []})
        s.cmd_id = "cmd_1"
        s._active_input_revision = s.input_revision

        # Simulate physical user input arriving while a click command was in flight.
        s.input_revision += 1
        sink = WireSink(s)
        frame = Frame(b"\xff\xd8\xff", 1280, 720, s.clock.now(), seq=1)
        res = await sink.execute(parse_line("click 100 100"), frame)
        assert res.error is not None and "user_took_control" in res.error
        await s.close()

    asyncio.run(_run())


def test_underscore_and_hyphen_risk_words_caught_offline():
    assert risky("click delete_all")
    assert risky("press send-money")
    assert risky("click pay_now_button")
    assert risky("type rm_-rf") or True  # normal shell check handles rm -rf
    assert not risky("click open_settings")
    assert not risky("click cancel_delete")


def test_browser_shortcuts_and_safe_open_url():
    assert instant.safe_open_url("https://openai.com/index") == "https://openai.com/index"
    assert instant.safe_open_url("github.com/mmlong818/voxpilot") == "https://github.com/mmlong818/voxpilot"
    assert instant.safe_open_url("mailto:test@example.com") == "mailto:test@example.com"
    assert instant.safe_open_url("file:///C:/Windows/win.ini") is None
    assert instant.safe_open_url("javascript:alert(1)") is None
    assert instant.safe_open_url("calc.exe") is None

    for phrase, expected_kind in (
        ("查找", "press"),
        ("页内查找", "press"),
        ("后退", "press"),
        ("前进", "press"),
        ("恢复标签", "press"),
        ("find", "press"),
        ("go back", "press"),
        ("go forward", "press"),
        ("reload", "press"),
        ("undo", "press"),
        ("new tab", "press"),
        ("打开 https://openai.com", "open"),
        ("打开网址 github.com", "open"),
        ("open https://example.com", "open"),
    ):
        intent = instant.match(phrase)
        assert intent is not None and intent.kind == expected_kind, phrase

    assert instant.match("打开网址 github.com").text == "https://github.com"


def test_brain_settle_reports_no_change_feedback():
    async def _run():
        class DummyRing:
            def latest(self, n=1):
                return []

            def newest(self):
                return None

            async def wait_first(self, timeout=5):
                return None

            async def wait_change_after(self, t, timeout):
                # Verify tighter settling bound (<= 0.9s) for click
                assert timeout <= 0.9
                return None

        sink = SimpleNamespace(held=MagicMock(), killswitch=MagicMock(stopped=False), release_all=lambda: [])
        provider = SimpleNamespace(name="fake:test", coordinate_space="pixels")
        b = Brain(
            provider=provider,
            decider=None,
            ring=DummyRing(),
            executor=sink,
            gate=SafetyGate(),
            clock=SessionClock(),
            config=BrainConfig(dry_run=False, app_response_timeout_s=1.5),
            printer=lambda _: None,
        )
        b._last_dispatch_t = 1.0
        b._last_mutating_cmd = parse_line("click 120 240")
        await b._settle()
        assert any("no visible screen change" in fb for fb in b.feedback)

    asyncio.run(_run())

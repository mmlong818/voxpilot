"""Regression tests for v0.3.21: repeated task execution reliability fixes."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
from PIL import Image, ImageDraw

from freefall.capture.gate import encode_jpeg
from freefall.clock import ActionTiming, SessionClock
from freefall.commands import parse_line
from freefall.config import Config
from freefall.elements import ElementStore
from freefall.memory import AppMemoryStore
from freefall.providers import _http
from freefall.providers.base import Message
from freefall.providers.openai_responses import OpenAIResponses
from freefall.routines import extract_replayable_steps
from freefall.server.dispatch import stale
from freefall.server.session import Session
from freefall.types import Frame


def _frame(color: tuple[int, int, int] = (240, 240, 240), *, t: float = 1.0, seq: int = 1) -> Frame:
    im = Image.new("RGB", (320, 200), color)
    draw = ImageDraw.Draw(im)
    draw.rectangle((80, 60, 140, 100), fill=(255, 255, 255))
    return Frame(jpeg=encode_jpeg(im), width=320, height=200, t=t, seq=seq)


def test_element_store_clear_prevents_stale_table_wait():
    async def _run():
        store = ElementStore()
        store.receive(
            {
                "table": "win_1",
                "frame_seq": 1,
                "frame": [320, 200],
                "elements": [{"n": 1, "role": "AXButton", "title": "Old", "x": 10, "y": 10, "w": 40, "h": 20}],
            }
        )
        assert store.latest is not None
        store.clear()
        assert store.latest is None
        assert store.received == 0
        # Should return None immediately without spinning 300ms
        got = await store.wait_for(5, 320, 200, timeout=0.3)
        assert got is None

    asyncio.run(_run())


def test_memory_filters_ephemeral_element_refs_and_reads_action_timing_command(tmp_path: Path):
    store = AppMemoryStore.in_data_dir(tmp_path)
    t1 = ActionTiming(1, 1, 'open "计算器"', 0.0, 0.1, 0.2, 0.3, 0.4, dispatched_t=0.5, app_response_t=0.8)
    t2 = ActionTiming(1, 2, "press #5", 0.0, 0.1, 0.2, 0.3, 0.4, dispatched_t=0.9, app_response_t=1.1)
    t3 = ActionTiming(1, 3, "press ctrl+c", 0.0, 0.1, 0.2, 0.3, 0.4, dispatched_t=1.2, app_response_t=1.3)

    assert store.record_task_attempt("calc", "打开计算器算 123*456", outcome="success", timings=[t1, t2, t3])
    recalled = store.recall_for_prompt(["calc"], user_text="计算器")
    assert 'open "计算器"' in recalled
    assert "press ctrl+c" in recalled
    # Ephemeral #5 MUST NOT pollute Run #2's prompt
    assert "press #5" not in recalled


def test_routines_exclude_ephemeral_element_ids():
    steps = extract_replayable_steps(['open "计算器" (ok)', "press #5 (ok)", 'type #2 "123" (ok)', "press return (ok)"])
    assert steps == ['open "计算器"', "press return"]


def test_stale_ignores_minor_jitter_but_detects_real_change():
    f1 = _frame((240, 240, 240), t=1.0, seq=1)
    # Tiny 1-step gray shift (e.g. cursor/antialias jitter)
    im_jitter = Image.new("RGB", (320, 200), (241, 241, 241))
    ImageDraw.Draw(im_jitter).rectangle((80, 60, 140, 100), fill=(254, 254, 254))
    f_jitter = Frame(jpeg=encode_jpeg(im_jitter), width=320, height=200, t=4.0, seq=2)

    # Real UI change at (100, 80): white button turned dark blue
    im_changed = Image.new("RGB", (320, 200), (240, 240, 240))
    ImageDraw.Draw(im_changed).rectangle((80, 60, 140, 100), fill=(20, 40, 180))
    f_changed = Frame(jpeg=encode_jpeg(im_changed), width=320, height=200, t=4.0, seq=3)

    cmd = parse_line("click 100 80", width=320, height=200)
    assert cmd is not None
    assert stale(cmd, f1, f_jitter, now=4.0) is False
    assert stale(cmd, f1, f_changed, now=4.0) is True


def test_session_fresh_accepts_verified_t():
    async def _run():
        s = Session(Config(), host_exec=True)
        f = _frame(t=1.0, seq=1)
        f.meta["verified_t"] = 3.5
        s.ring.push(f)
        s.fresh_after = 2.0
        await s.fresh()
        assert s.fresh_after is None

    asyncio.run(_run())


def test_openai_responses_retries_once_on_stale_keepalive_disconnect(monkeypatch):
    async def _run():
        calls = {"n": 0}

        class _FakeStreamResp:
            is_success = True
            status_code = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_lines(self):
                yield 'data: {"type":"response.output_text.delta","delta":"done \\"ok\\"\\n"}'
                yield 'data: {"type":"response.completed","response":{"usage":{"input_tokens":10,"output_tokens":5}}}'

        class _FakeClient:
            is_closed = False

            def stream(self, *args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
                return _FakeStreamResp()

            async def aclose(self):
                self.is_closed = True

        fake_clients = [_FakeClient(), _FakeClient()]
        monkeypatch.setattr(_http, "client", lambda _base="": fake_clients[min(calls["n"], len(fake_clients) - 1)])

        async def _noop_reset(_base=""):
            pass

        monkeypatch.setattr(_http, "reset", _noop_reset)

        prov = OpenAIResponses(model="gpt-6.1-terra", api_key="sk-test", base_url="https://api.openai.com/v1")
        chunks = [c async for c in prov.stream([Message("user", "test")])]
        assert calls["n"] == 2
        assert "".join(chunks) == 'done "ok"\n'

    asyncio.run(_run())


def test_repeated_same_task_succeeds_three_times_in_a_row(tmp_path: Path):
    """End-to-end Session test: run the exact same task 3 times in one session without state poisoning."""

    async def _run():
        sent: list[dict] = []

        class _WS:
            async def send(self, payload):
                if isinstance(payload, str):
                    sent.append(json.loads(payload))

        cfg = Config(data_dir=str(tmp_path), provider="fake:demo", decider="local")
        s = Session(cfg, ws=_WS(), host_exec=True)
        s.modes = {"dry-run", "drive"}
        s.mode = "dry-run"
        s.ring.push(_frame(t=1.0, seq=1))

        for run_idx in range(3):
            sent.clear()
            desc = await s.start("打开计算器，帮我计算 123 × 456", mode="dry-run")
            assert desc is not None
            assert s.job is not None
            await s.job
            errors = [m for m in sent if m["type"] == "error"]
            assert errors == [], f"Run #{run_idx + 1} failed unexpectedly: {errors}"
            assert s.elements.latest is None

        await s.close()

    asyncio.run(_run())

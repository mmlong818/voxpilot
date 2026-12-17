"""Offline tests for v0.3.20: crisp native-DPI inspect vision & local scheduled tasks."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain.loop import Brain, BrainConfig
from freefall.capture.gate import downscale, encode_jpeg, encode_png
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import Command
from freefall.config import Config
from freefall.decide import get_decider
from freefall.providers.openai_responses import image_part
from freefall.safety.gate import SafetyGate
from freefall.scheduler import ScheduleStore, compute_next_run, format_schedule_label
from freefall.server.session import Session
from freefall.tasks import TaskStore
from freefall.types import DisplayGeometry, Frame


def _make_sample_image(w: int = 320, h: int = 200) -> Image.Image:
    im = Image.new("RGB", (w, h), (248, 250, 252))
    draw = ImageDraw.Draw(im)
    draw.rectangle((40, 40, 200, 120), fill=(255, 255, 255), outline=(15, 23, 42))
    draw.line((50, 60, 180, 60), fill=(220, 38, 38), width=2)
    draw.line((50, 80, 180, 80), fill=(37, 99, 235), width=2)
    return im


def test_crisp_defaults_and_encoders():
    cfg = Config()
    assert cfg.max_edge >= 1600
    assert cfg.jpeg_quality >= 84

    im = _make_sample_image(640, 400)
    scaled = downscale(im, 320)
    assert scaled.size == (320, 200)

    jpg = encode_jpeg(im)
    assert jpg[:2] == b"\xff\xd8"
    png = encode_png(im)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_openai_image_part_detects_png_and_high_detail_for_inspect():
    im = _make_sample_image(120, 80)
    full_frame = Frame(jpeg=encode_jpeg(im), width=120, height=80, t=1.0, label="")
    full_part = image_part(full_frame)
    assert full_part["image_url"].startswith("data:image/jpeg;base64,")
    assert "detail" not in full_part

    inspect_frame = Frame(jpeg=encode_png(im), width=120, height=80, t=1.0, label="inspect (10, 10, 250, 150)")
    inspect_part = image_part(inspect_frame)
    assert inspect_part["image_url"].startswith("data:image/png;base64,")
    assert inspect_part["detail"] == "high"


def test_brain_inspect_pads_tiny_box_and_uses_native_region_grabber():
    im = _make_sample_image(1600, 900)
    disp = DisplayGeometry(display_id=1, x=0, y=0, width_pt=2560, height_pt=1440, scale=1.0)
    frame = Frame(jpeg=encode_jpeg(im), width=1600, height=900, t=1.0, display=disp)

    grabbed_boxes: list[tuple[int, int, int, int]] = []

    def fake_grabber(f: Frame, box: tuple[int, int, int, int]) -> Image.Image:
        grabbed_boxes.append(box)
        # Return a crisp native high-res region (e.g. 1.6x physical pixels)
        native_w = round((box[2] - box[0]) * 1.6)
        native_h = round((box[3] - box[1]) * 1.6)
        return _make_sample_image(native_w, native_h)

    clock = SessionClock()
    ring = FrameRing(4)
    ring.push(frame)
    decider = get_decider("local", Config())
    brain = Brain(
        provider=type("P", (), {"name": "fake", "coordinate_space": "pixels", "timing": None})(),
        decider=decider,
        ring=ring,
        executor=Executor(DryRunBackend(), clock, live=False),
        clock=clock,
        tasks=TaskStore(),
        gate=SafetyGate(decider, live=False),
        config=BrainConfig(dry_run=True),
        region_grabber=fake_grabber,
    )
    # Ask for a tiny 40x20 box around a small quota badge
    cmd = Command("inspect", {"x": 500, "y": 300, "w": 40, "h": 20}, "inspect 500 300 40 20")
    brain._inspect(cmd, frame)

    assert len(grabbed_boxes) == 1
    x0, y0, x1, y1 = grabbed_boxes[0]
    # Symmetrically padded to at least 240x140 so surrounding labels/digits aren't sliced off
    assert x1 - x0 >= 240
    assert y1 - y0 >= 140
    assert len(brain.extra_images) == 1
    extra = brain.extra_images[0]
    assert extra.jpeg[:8] == b"\x89PNG\r\n\x1a\n"
    assert extra.label.startswith("inspect ")
    assert any("native full-DPI lossless PNG" in fb for fb in brain.feedback)


def test_session_grab_host_region_applies_privacy_mask():
    disp = DisplayGeometry(display_id=1, x=0, y=0, width_pt=2000, height_pt=1000, scale=1.0)
    frame = Frame(jpeg=encode_jpeg(_make_sample_image(1000, 500)), width=1000, height=500, t=1.0, display=disp)

    class _FakeBackend:
        def grab_region(self, display, left, top, width, height):
            # Bright white native region
            return Image.new("RGB", (width, height), (255, 255, 255))

    class _FakeCapturer:
        backend = _FakeBackend()

        @staticmethod
        def mask_provider(_dims, _display):
            # Password field at native display coords (1040, 220, 120, 40)
            return [(1040, 220, 120, 40)]

    s = Session(Config(), host_exec=True)
    s.capture = _FakeCapturer()
    # Screenshot box (500, 100, 620, 170) maps 2x to native (1000, 200, 1240, 340)
    out = s._grab_host_region(frame, (500, 100, 620, 170))
    assert out is not None
    assert out.size == (240, 140)
    # Pixel inside masked password rect at local (60, 30) MUST be blacked out
    assert out.getpixel((60, 30)) == (0, 0, 0)
    # Pixel outside masked password rect at local (10, 10) stays white
    assert out.getpixel((10, 10)) == (255, 255, 255)


def test_scheduler_store_lifecycle_and_due_math(tmp_path: Path):
    store = ScheduleStore.in_data_dir(tmp_path)
    base_dt = datetime(2026, 12, 17, 8, 30, 0)
    base_ts = base_dt.timestamp()

    # Daily at 09:00 -> same day 09:00
    j_daily = store.save(
        {"name": "每日查额度", "command": "查看剩余额度", "kind": "daily", "time_hhmm": "09:00"},
        now=base_ts,
    )
    assert datetime.fromtimestamp(j_daily.next_run_at).strftime("%Y-%m-%d %H:%M") == "2026-12-17 09:00"
    assert format_schedule_label(j_daily) == "每天 09:00"

    # Interval < 15 min is rejected
    with pytest.raises(ValueError, match="15"):
        store.save({"command": "刷屏", "kind": "interval", "interval_min": 5}, now=base_ts)

    # Interval 120 min -> +2h
    j_int = store.save(
        {"command": "整理下载文件夹", "kind": "interval", "interval_min": 120},
        now=base_ts,
    )
    assert abs(j_int.next_run_at - (base_ts + 7200)) < 1.0
    assert format_schedule_label(j_int) == "每 2 小时"

    # Once after 30 min -> auto-disables after mark_started
    j_once = store.save(
        {"command": "提醒喝水", "kind": "once", "delay_min": 30},
        now=base_ts,
    )
    assert not store.due_jobs(now=base_ts + 600)
    due = store.due_jobs(now=base_ts + 1805)
    assert {j.id for j in due} == {j_daily.id, j_once.id}

    store.mark_started(j_once.id, now=base_ts + 1805)
    reloaded_once = store.get(j_once.id)
    assert reloaded_once is not None
    assert reloaded_once.enabled is False
    assert reloaded_once.next_run_at == 0.0
    assert reloaded_once.run_count == 1

    # Toggle daily off -> pauses; toggle on -> recomputes next run
    store.toggle(j_daily.id, enabled=False, now=base_ts + 1805)
    assert store.get(j_daily.id).enabled is False
    store.toggle(j_daily.id, enabled=True, now=base_ts + 1805)
    assert store.get(j_daily.id).enabled is True
    assert store.get(j_daily.id).next_run_at > base_ts + 1805

    # Delete
    assert store.delete(j_int.id) is True
    assert store.get(j_int.id) is None


def test_session_schedule_protocol_roundtrip(tmp_path: Path):
    async def _run():
        sent: list[dict] = []

        class _WS:
            async def send(self, payload):
                if isinstance(payload, str):
                    sent.append(json.loads(payload))

        cfg = Config(data_dir=str(tmp_path))
        s = Session(cfg, ws=_WS(), host_exec=False)

        await s.receive(json.dumps({"type": "schedule.list", "data": {}}))
        assert sent[-1]["type"] == "schedules.updated"
        assert sent[-1]["data"]["schedules"] == []

        await s.receive(
            json.dumps(
                {
                    "type": "schedule.save",
                    "data": {
                        "name": "早间检查",
                        "command": "刷新电脑记忆",
                        "kind": "daily",
                        "time_hhmm": "09:30",
                    },
                }
            )
        )
        assert sent[-1]["type"] == "schedules.updated"
        items = sent[-1]["data"]["schedules"]
        assert len(items) == 1
        sid = items[0]["id"]
        assert items[0]["schedule_label"] == "每天 09:30"

        await s.receive(json.dumps({"type": "schedule.toggle", "data": {"id": sid, "enabled": False}}))
        assert sent[-1]["data"]["schedules"][0]["enabled"] is False

        await s.receive(json.dumps({"type": "schedule.run_now", "data": {"id": sid}}))
        # "刷新电脑记忆" completes inline and marks last_status = "ok"
        sched_updates = [m for m in sent if m["type"] == "schedules.updated"]
        assert sched_updates[-1]["data"]["schedules"][0]["last_status"] == "ok"

        await s.receive(json.dumps({"type": "schedule.delete", "data": {"id": sid}}))
        assert sent[-1]["data"]["schedules"] == []
        await s.close()

    asyncio.run(_run())

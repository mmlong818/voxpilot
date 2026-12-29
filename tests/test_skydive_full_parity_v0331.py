"""Offline tests for VoxPilot v0.3.31 full Skydive parity:
1. Freehand ink (`polyline`, `label`, `bg on/off`) & mixed-axis relative coords (`+0 320`, `500 +25`)
2. Encrypted local SQLite task workspace + VFS scratchpad + HTML5/MP4 task session recorder
3. OpenAI WebRTC SDP proxy (`exchange_webrtc_sdp` + model fallback) & Session `live.webrtc.offer` / `live.tool.call`
"""
from __future__ import annotations

import asyncio
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from freefall.act.mapping import Mapping
from freefall.act.events import HeldState, plan_events
from freefall.commands import Rejected, format_command, grid_to_frame, parse_line
from freefall.config import Config
from freefall.live.webrtc import exchange_webrtc_sdp
from freefall.server.dispatch import WireSink
from freefall.server.session import Session
from freefall.session_recorder import TaskSessionRecorder
from freefall.workspace import EncryptedTaskWorkspace, normalize_vfs_path


def _make_jpeg(w: int = 1280, h: int = 720, color: tuple[int, int, int] = (30, 60, 120)) -> bytes:
    im = Image.new("RGB", (w, h), color)
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=75)
    return buf.getvalue()


class _FakeWS:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def send(self, payload) -> None:
        if isinstance(payload, str):
            self.events.append(json.loads(payload))


# ------------------------------------------------------------------ Gap 3: Freehand Ink & Mixed-Axis Relative Coords


def test_parse_polyline_label_and_backdrop():
    poly = parse_line("polyline 100 100 240 160 380 120 red")
    assert poly is not None and not isinstance(poly, Rejected)
    assert poly.verb == "polyline"
    assert poly.args["points"] == [(100, 100), (240, 160), (380, 120)]
    assert poly.args["color"] == "#dc2626"
    assert format_command(poly).startswith("polyline ")

    lbl = parse_line('label 500 300 green "点击这里开始"')
    assert lbl is not None and not isinstance(lbl, Rejected)
    assert lbl.verb == "label"
    assert lbl.args["x"] == 500 and lbl.args["y"] == 300
    assert lbl.args["color"] == "#16a34a"
    assert lbl.args["text"] == "点击这里开始"

    bg_on = parse_line("bg on")
    assert bg_on is not None and not isinstance(bg_on, Rejected)
    assert bg_on.verb == "backdrop"
    assert bg_on.args["on"] is True

    bg_off = parse_line("bg off")
    assert bg_off is not None and not isinstance(bg_off, Rejected)
    assert bg_off.verb == "backdrop"
    assert bg_off.args["on"] is False


def test_mixed_axis_relative_coordinates_parse_and_resolve():
    cmd_x = parse_line("click +0 320")
    assert cmd_x is not None and not isinstance(cmd_x, Rejected)
    assert cmd_x.args["rel_x"] is True
    assert cmd_x.args["rel_y"] is False
    assert cmd_x.args["x"] == 0
    assert cmd_x.args["y"] == 320

    cmd_y = parse_line("move 500 +25")
    assert cmd_y is not None and not isinstance(cmd_y, Rejected)
    assert cmd_y.args["rel_x"] is False
    assert cmd_y.args["rel_y"] is True
    assert cmd_y.args["x"] == 500
    assert cmd_y.args["y"] == 25

    cmd_both = parse_line("move +0 -25")
    assert cmd_both is not None and not isinstance(cmd_both, Rejected)
    assert cmd_both.args.get("rel") is True
    assert cmd_both.args["x"] == 0 and cmd_both.args["y"] == -25

    # Pure unsigned negative coordinate without explicit + axis stays Rejected
    assert isinstance(parse_line("click -5 10"), Rejected)

    # Mixed-axis norm1000 scaling only scales the absolute axis, keeping the relative delta untouched
    scaled = grid_to_frame(cmd_x, 1920, 1080)
    assert scaled.args["x"] == 0
    assert scaled.args["y"] == int(320 * 1080 / 1000)

    # plan_events resolves mixed-axis coordinates against HeldState.last_pointer=(400, 200)
    mapping = Mapping(shot_w=1920, shot_h=1080, width_pt=1920.0, height_pt=1080.0, origin_x=0.0, origin_y=0.0)
    h1 = HeldState(last_pointer=(400.0, 200.0))
    events = plan_events(cmd_x, mapping, h1)
    assert events
    assert events[0].x == 400.0
    assert events[0].y == 320.5

    h2 = HeldState(last_pointer=(400.0, 200.0))
    events_y = plan_events(cmd_y, mapping, h2)
    assert events_y[0].x == 500.5
    assert events_y[0].y == 225.0

    h3 = HeldState(last_pointer=(400.0, 200.0))
    events_both = plan_events(cmd_both, mapping, h3)
    assert events_both[0].x == 400.0
    assert events_both[0].y == 175.0


def test_wire_sink_emits_polyline_label_and_backdrop_ink(tmp_path):
    ws = _FakeWS()
    cfg = Config()
    cfg.data_dir = tmp_path
    sess = Session(cfg, ws=ws, host_exec=False)
    sink = WireSink(sess)

    async def _run():
        for line in (
            "bg on",
            "polyline 100 100 200 180 320 140 amber",
            'label 200 180 blue "下一步"',
            "bg off",
        ):
            cmd = parse_line(line)
            assert cmd is not None and not isinstance(cmd, Rejected)
            await sink._emit_guide_ink(cmd)
        await sess.close()

    asyncio.run(_run())
    ink = [e["data"] for e in ws.events if e["type"] == "ink.draw"]
    assert [d["shape"] for d in ink] == ["backdrop", "polyline", "text", "backdrop"]
    assert ink[0]["params"]["on"] is True
    assert ink[1]["params"]["points"] == [[100, 100], [200, 180], [320, 140]]
    assert ink[2]["params"]["text"] == "下一步"
    assert ink[3]["params"]["on"] is False


# ------------------------------------------------------------------ Gap 4: Encrypted Workspace & Task Recorder


def test_encrypted_workspace_roundtrip_ciphertext_and_vfs_guards(tmp_path):
    ws = EncryptedTaskWorkspace.in_data_dir(tmp_path)
    try:
        fake_tok = "sk" + "-proj-" + ("A" * 24) + "123456"
        secret_note = f"Draft invoice #42 with API key {fake_tok}"
        ws.upsert_task(
            "t_1",
            title="核对发票",
            status="done",
            summary="已核对并汇总金额 9980 元",
            evidence="Invoice verified",
            steps_count=3,
        )
        ws.write_file("notes/todo.md", secret_note, task_id="t_1")
        ws.append_history(task_id="t_1", role="user", kind="task", text="帮我整理报销清单")

        # Raw SQLite file bytes on disk MUST NOT contain plaintext VFS content or raw API key
        raw_db = (tmp_path / "workspace.sqlite3").read_bytes()
        assert b"Draft invoice #42" not in raw_db
        assert fake_tok[:16].encode("ascii") not in raw_db
        assert "已核对并汇总金额".encode("utf-8") not in raw_db

        # Decrypted read succeeds and secrets were redacted before sealing
        content = ws.read_file("notes/todo.md")
        assert content is not None
        assert "Draft invoice #42" in content
        assert fake_tok[:16] not in content

        # Revision increments on overwrite
        meta = ws.write_file("notes/todo.md", "Updated checklist", task_id="t_1")
        assert meta["revision"] == 2
        assert ws.read_file("notes/todo.md") == "Updated checklist"

        # History search works over decrypted entries
        hits = ws.search_history("报销")
        assert len(hits) == 1
        assert "报销清单" in hits[0]["text"]

        # Tamper detection on sealed blob
        blob = ws._cipher.seal(b"hello")
        tampered = bytearray(blob)
        tampered[-1] ^= 0xFF
        with pytest.raises(ValueError):
            ws._cipher.open(bytes(tampered))

        # VFS path traversal and Windows reserved names are blocked
        for bad in ("../etc/passwd", "/abs/path", "C:evil.txt", "CON.txt", "a/b/c/d/e.txt", "nul"):
            with pytest.raises(ValueError):
                normalize_vfs_path(bad)
        assert normalize_vfs_path("notes\\draft_1.md") == "notes/draft_1.md"

        assert ws.delete_file("notes/todo.md") is True
        assert ws.read_file("notes/todo.md") is None
    finally:
        ws.close()


def test_task_session_recorder_generates_html5_replay_and_workspace_index(tmp_path):
    rec_dir = tmp_path / "Recordings"
    rec = TaskSessionRecorder(task_id="task_99", title="打开计算器并算 12+34", out_dir=rec_dir)
    jpeg = _make_jpeg(1600, 900)
    f1 = SimpleNamespace(seq=1, jpeg=jpeg)
    f2 = SimpleNamespace(seq=2, jpeg=jpeg)
    assert rec.capture_frame(f1, caption="步骤 1：打开计算器") is True
    # Duplicate seq without caption is deduplicated
    assert rec.capture_frame(f1, caption="") is False
    assert rec.capture_frame(f2, caption="步骤 2：输入 12+34=46") is True

    with patch("freefall.session_recorder.shutil.which", return_value=None):
        art = rec.save(status="done", summary="计算结果为 46")
    assert art is not None
    assert art.frame_count == 2
    assert art.mp4_path == ""
    html_file = tmp_path / "Recordings" / art.html_path.rsplit("/", 1)[-1]
    assert html_file.is_file()
    html_text = html_file.read_text(encoding="utf-8")
    assert "VoxPilot 任务过程回放" in html_text
    assert "步骤 2：输入 12+34=46" in html_text
    assert "data:image/jpeg;base64," in html_text

    # Register & delete via EncryptedTaskWorkspace removes the disk file too
    ws = EncryptedTaskWorkspace.in_data_dir(tmp_path / "ws")
    try:
        ws.register_recording(
            recording_id=art.id,
            task_id=art.task_id,
            title=art.title,
            file_path=art.html_path,
            frame_count=art.frame_count,
            duration_s=art.duration_s,
        )
        listed = ws.list_recordings()
        assert len(listed) == 1 and listed[0]["exists"] is True
        assert ws.delete_recording(art.id, remove_files=True) is True
        assert not html_file.exists()
        assert ws.list_recordings() == []
    finally:
        ws.close()


# ------------------------------------------------------------------ Gap 1: WebRTC SDP Exchange & Session Bridge


def test_exchange_webrtc_sdp_handles_gpt_live_fallback(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy-key-123456")
    cfg = Config()

    calls: list[dict] = []

    class _FakeResp:
        def __init__(self, status_code: int, text: str, headers: dict | None = None):
            self.status_code = status_code
            self.text = text
            self.headers = headers or {}

    async def _fake_post(url, **kwargs):
        calls.append({"url": url, "kwargs": kwargs})
        if len(calls) == 1:
            return _FakeResp(403, '{"error":{"message":"model gpt-live-1.2 not enabled"}}')
        return _FakeResp(
            201,
            "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n",
            {"location": "https://api.openai.com/v1/realtime/calls/call_abc123"},
        )

    fake_http = SimpleNamespace(post=AsyncMock(side_effect=_fake_post))

    async def _run():
        with patch("freefall.live.webrtc._http.client", return_value=fake_http):
            ans = await exchange_webrtc_sdp(
                sdp_offer="v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n",
                cfg=cfg,
                model_spec="openai-live:gpt-live-1.2",
            )
            assert ans.model == "gpt-realtime-2.1"
            assert ans.call_id == "call_abc123"
            assert "v=0" in ans.sdp
            assert "GPT-Realtime-2.1" in ans.fallback_reason
            assert len(calls) == 2

    asyncio.run(_run())


def test_session_handles_workspace_webrtc_offer_and_live_tool_call(tmp_path):
    ws = _FakeWS()
    cfg = Config()
    cfg.data_dir = tmp_path
    sess = Session(cfg, ws=ws, host_exec=False)

    async def _run():
        await sess.create(
            {
                "client": "test",
                "mode": "dry-run",
                "live_transport": "webrtc",
                "save_recordings": True,
            }
        )
        assert sess.live_transport == "webrtc"
        assert sess.save_recordings is True

        # Workspace file write & delete
        await sess.receive(
            json.dumps(
                {
                    "type": "workspace.file.write",
                    "data": {"path": "drafts/plan.md", "content": "step 1: open calc"},
                }
            )
        )
        ws_events = [e for e in ws.events if e["type"] == "workspace.updated"]
        assert ws_events
        assert any(f["path"] == "drafts/plan.md" for f in ws_events[-1]["data"]["files"])

        # WebRTC SDP offer -> live.webrtc.answer
        fake_ans = SimpleNamespace(
            sdp="v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n",
            model="gpt-live-1.2",
            fallback_reason="",
        )
        with patch("freefall.live.webrtc.exchange_webrtc_sdp", AsyncMock(return_value=fake_ans)):
            await sess.receive(
                json.dumps(
                    {
                        "type": "live.webrtc.offer",
                        "data": {
                            "offer_id": "off_1",
                            "sdp": "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n",
                            "provider": "openai-live:gpt-live-1.2",
                            "has_video": True,
                        },
                    }
                )
            )
        ans_events = [e for e in ws.events if e["type"] == "live.webrtc.answer"]
        assert len(ans_events) == 1
        assert ans_events[0]["data"]["ok"] is True
        assert ans_events[0]["data"]["model"] == "gpt-live-1.2"

        # Live tool bridge: `say` tool returns live.tool.result and emits say
        await sess.receive(
            json.dumps(
                {
                    "type": "live.tool.call",
                    "data": {"call_id": "call_1", "name": "say", "args": {"text": "好的，马上打开"}},
                }
            )
        )
        tool_res = [e for e in ws.events if e["type"] == "live.tool.result"]
        assert len(tool_res) == 1
        assert tool_res[0]["data"]["call_id"] == "call_1"
        assert tool_res[0]["data"]["result"]["ok"] is True
        assert any(e["type"] == "say" and "马上打开" in e["data"]["text"] for e in ws.events)

        await sess.close()

    asyncio.run(_run())

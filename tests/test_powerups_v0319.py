"""Offline tests for VoxPilot v0.3.19:
1. Watch-Me-Do Demonstration Recorder (recorder.py)
2. Clean Browser Loopback CDP (browser_cdp.py) & Safe Local File Tools (file_tools.py)
3. Multi-Step Progress & Auto Self-Recovery Strategy Escalation (brain/loop.py)
"""
from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

from freefall.brain.loop import Brain, BrainConfig
from freefall.browser_cdp import BrowserDomSnapshot, select_active_cdp_target
from freefall.clock import SessionClock
from freefall.commands import Command
from freefall.config import Config
from freefall.file_tools import (
    build_file_context_hint,
    detect_organize_request,
    execute_folder_organize,
    find_local_files,
    is_safe_user_path,
    plan_folder_organize,
    read_local_document_excerpt,
)
from freefall.memory import get_memory_hub
from freefall.recorder import DemoRecorder
from freefall.routines import RoutineStore
from freefall.server.session import Session


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload):
        if isinstance(payload, str):
            self.sent.append(json.loads(payload))


# ---------------------------------------------------------------------------
# Direction 1: Watch-Me-Do Demonstration Recorder
# ---------------------------------------------------------------------------


def test_demo_recorder_records_actions_protects_privacy_and_commits_memory_and_routine(tmp_path):
    current_app = ["剪映"]
    controls = {
        (500, 300): {"role": "button", "label": "导出视频"},
        (520, 320): {"role": "password", "label": "登录密码"},
    }
    rec = DemoRecorder(
        app_resolver=lambda: current_app[0],
        coord_mapper=lambda x, y: (x, y),
        control_inspector=lambda x, y: controls.get((x, y)),
    )
    st = rec.start("导出剪映工程")
    assert st["recording"] is True

    # Normal click + rapid second click -> upgraded to double click
    assert rec.feed_event("left_down", x=500, y=300, now=1.0) is True
    assert rec.feed_event("left_down", x=502, y=301, now=1.2) is True

    # Plain character keystrokes MUST NOT be recorded (privacy!)
    assert rec.feed_event("key_down", vk=ord("A"), now=1.5) is False
    assert rec.feed_event("key_down", vk=ord("1"), now=1.6) is False

    # Modifier shortcut Ctrl+E MUST be recorded
    assert rec.feed_event("key_down", vk=0x11, now=2.0) is False  # Ctrl down
    assert rec.feed_event("key_down", vk=ord("E"), now=2.05) is True
    assert rec.feed_event("key_up", vk=0x11, now=2.1) is False  # Ctrl up

    # Click on password control must NOT store sensitive label
    assert rec.feed_event("left_down", x=520, y=320, now=3.0) is True

    # VoxPilot's own window must be ignored completely
    current_app[0] = "VoxPilot"
    assert rec.feed_event("left_down", x=100, y=20, now=3.5) is False

    out = rec.stop_and_commit(data_dir=tmp_path, save_routine=True)
    assert out["recording"] is False
    assert out["saved_routine"] == "导出剪映工程"
    assert "double 502 301" in out["preview_steps"]
    assert "press ctrl+e" in out["preview_steps"]

    # Saved into RoutineStore
    routines = RoutineStore.in_data_dir(tmp_path).list()
    assert any(r["name"] == "导出剪映工程" for r in routines)

    # Distilled into AppMemoryStore (with non-sensitive control, NEVER password!)
    recalled = get_memory_hub(tmp_path).apps.recall_for_prompt(["剪映"])
    assert "导出视频" in recalled
    assert "press ctrl+e" in recalled
    assert "登录密码" not in recalled


def test_session_demo_protocol_events_roundtrip(tmp_path):
    async def _run():
        cfg = Config(data_dir=str(tmp_path), provider="fake:demo")
        ws = _FakeWS()
        s = Session(cfg, ws, host_exec=False)
        await s.create({"mode": "dry-run", "modes": ["dry-run"]})

        await s.receive(json.dumps({"type": "demo.start", "data": {"name": "测试示范"}}))
        states = [e["data"] for e in ws.sent if e["type"] == "demo.state"]
        assert states and states[-1]["recording"] is True

        await s.receive(json.dumps({"type": "demo.cancel", "data": {}}))
        states = [e["data"] for e in ws.sent if e["type"] == "demo.state"]
        assert states[-1]["recording"] is False

        await s.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Direction 2: Clean Browser CDP & Safe Local File Tools
# ---------------------------------------------------------------------------


def test_cdp_target_selection_enforces_loopback_and_formats_dom_summary():
    targets = [
        {"type": "page", "url": "https://evil.example", "webSocketDebuggerUrl": "ws://192.168.1.9:9222/devtools/page/1"},
        {"type": "page", "url": "about:blank", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/2"},
        {"type": "page", "title": "机票比价", "url": "https://flights.example.com", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/3"},
    ]
    picked = select_active_cdp_target(targets)
    assert picked is not None
    assert picked["url"] == "https://flights.example.com"

    snap = BrowserDomSnapshot(
        title="机票比价",
        url="https://flights.example.com",
        visible_text="上海到北京 明天最低 ¥580 起飞 08:30",
        items=[{"role": "button", "text": "立即预订", "x": 640, "y": 420}],
    )
    prompt = snap.prompt_summary()
    assert "机票比价" in prompt
    assert "立即预订(button@640,420)" in prompt
    assert "¥580" in prompt


def test_safe_file_tools_search_docx_xlsx_and_non_destructive_organize(tmp_path):
    home = tmp_path / "home"
    desktop = home / "Desktop"
    downloads = home / "Downloads"
    desktop.mkdir(parents=True)
    downloads.mkdir(parents=True)

    # Create safe files + forbidden secret files
    txt_file = desktop / "季度汇报.txt"
    txt_file.write_text("本季度营收同比增长 32%，核心增长来自自动化产品。", encoding="utf-8")
    secret_env = desktop / ".env"
    secret_env.write_text("OPENAI_API_KEY=sk-secret", encoding="utf-8")
    ssh_dir = home / ".ssh"
    ssh_dir.mkdir()
    ssh_key = ssh_dir / "id_rsa"
    ssh_key.write_text("PRIVATE KEY", encoding="utf-8")

    # Minimal valid .docx & .xlsx using stdlib zipfile
    docx_file = desktop / "合作合同.docx"
    with zipfile.ZipFile(docx_file, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>甲方与乙方达成长期技术合作协议。</w:t></w:r></w:p></w:body></w:document>",
        )

    xlsx_file = downloads / "销售数据.xlsx"
    with zipfile.ZipFile(xlsx_file, "w") as zf:
        zf.writestr(
            "xl/sharedStrings.xml",
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>产品</t></si><si><t>金额</t></si><si><t>VoxPilot</t></si></sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>'
            '<row r="2"><c t="s"><v>2</v></c><c><v>9900</v></c></row>'
            "</sheetData></worksheet>",
        )

    # Security boundaries
    assert is_safe_user_path(txt_file, home_dir=home) is True
    assert is_safe_user_path(secret_env, home_dir=home) is False
    assert is_safe_user_path(ssh_key, home_dir=home) is False
    assert is_safe_user_path(Path("/etc/passwd"), home_dir=home) is False

    # Search & read-only excerpting
    assert "长期技术合作协议" in (read_local_document_excerpt(docx_file, home_dir=home) or "")
    xlsx_text = read_local_document_excerpt(xlsx_file, home_dir=home) or ""
    assert "VoxPilot | 9900" in xlsx_text

    hint = build_file_context_hint("帮我总结桌面上季度汇报的内容", home_dir=home)
    assert "季度汇报.txt" in hint
    assert "同比增长 32%" in hint
    assert ".env" not in hint

    # Safe non-destructive folder organizing (with collision auto-rename)
    (downloads / "发票.pdf").write_bytes(b"%PDF-1.4")
    (downloads / "合影.png").write_bytes(b"\x89PNG")
    (downloads / "PDF文档").mkdir()
    (downloads / "PDF文档" / "发票.pdf").write_bytes(b"existing-keep-me")

    req = detect_organize_request("帮我按类型整理下载文件夹", home_dir=home)
    assert req is not None and req[0] == downloads and req[1] == "by_type"

    plan = plan_folder_organize(downloads, mode="by_type", home_dir=home)
    assert plan is not None and len(plan.moves) == 3
    moved = execute_folder_organize(plan, home_dir=home)
    assert moved == 3
    # Existing file untouched, collision saved as 发票_1.pdf!
    assert (downloads / "PDF文档" / "发票.pdf").read_bytes() == b"existing-keep-me"
    assert (downloads / "PDF文档" / "发票_1.pdf").is_file()
    assert (downloads / "表格" / "销售数据.xlsx").is_file()
    assert (downloads / "图片" / "合影.png").is_file()


# ---------------------------------------------------------------------------
# Direction 3: Live Progress & Auto Self-Recovery Strategy Escalation
# ---------------------------------------------------------------------------


def test_brain_self_recovery_escalates_on_second_stale_click_and_emits_progress():
    class _StaleRing:
        async def wait_change_after(self, *_a, **_kw):
            return None

    class _DummyExec:
        killswitch = SimpleNamespace(stopped=False, reason=None)

    progress_events: list[dict] = []
    b = Brain(
        provider=SimpleNamespace(name="fake:test"),
        decider=None,
        ring=_StaleRing(),
        executor=_DummyExec(),
        clock=SessionClock(),
        gate=None,
        config=BrainConfig(dry_run=False, loop_guard_limit=3, app_response_timeout_s=0.05),
        on_progress=lambda p: progress_events.append(p),
    )
    b._current_turn = 2
    cmd = Command("click", {"x": 300, "y": 400}, "click 300 400", 0)

    async def _run():
        # 1st stale click -> normal notice
        b._last_dispatch_t = 1.0
        b._last_mutating_cmd = cmd
        await b._settle()
        assert b._stale_action_streak == 1
        assert b._recoveries == 0

        # 2nd stale click -> Auto Self-Recovery strategy switch!
        b._last_dispatch_t = 2.0
        b._last_mutating_cmd = cmd
        await b._settle()
        assert b._stale_action_streak == 2
        assert b._recoveries == 1
        assert any("SELF-RECOVERY (Strategy Switch)" in fb for fb in b.feedback)
        assert any(p["status"] == "recovering" for p in progress_events)

        # 3rd stale click -> LoopGuard pauses cleanly
        b._last_dispatch_t = 3.0
        b._last_mutating_cmd = cmd
        await b._settle()
        assert b._loop_guard_reason is not None

    asyncio.run(_run())

"""Offline unit & integration tests for VoxPilot v0.3.18 Persistent Memory System."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from freefall.config import Config
from freefall.memory import (
    AppMemoryStore,
    EnvAtlas,
    MemoryHub,
    sanitize_action_for_memory,
)
from freefall.server.session import Session


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload):
        if isinstance(payload, str):
            self.sent.append(json.loads(payload))


def test_env_atlas_scans_persists_skips_sensitive_and_refreshes(tmp_path):
    fake_home = tmp_path / "home"
    (fake_home / "Desktop" / "发票归档").mkdir(parents=True)
    (fake_home / "Documents" / "项目资料").mkdir(parents=True)
    (fake_home / "Downloads").mkdir(parents=True)
    # Sensitive & noise dirs that MUST be excluded
    (fake_home / "Desktop" / ".ssh").mkdir(parents=True)
    (fake_home / "Documents" / "node_modules").mkdir(parents=True)
    (fake_home / "Documents" / "密码备份").mkdir(parents=True)
    (fake_home / "Documents" / ".git").mkdir(parents=True)

    atlas_path = tmp_path / "data" / "env-atlas.json"
    atlas = EnvAtlas(atlas_path, home_dir=fake_home)
    assert atlas.is_stale()
    stats = atlas.refresh_sync()
    assert atlas_path.is_file()
    assert stats["folders_count"] >= 4
    assert not atlas.is_stale()

    summary = atlas.prompt_summary("帮我找桌面上的发票归档")
    assert "发票归档" in summary
    assert ".ssh" not in summary
    assert "node_modules" not in summary
    assert "密码备份" not in summary
    assert ".git" not in summary

    # Reload from disk without re-scanning
    reloaded = EnvAtlas(atlas_path, home_dir=fake_home)
    assert reloaded.stats()["folders_count"] == stats["folders_count"]
    assert "项目资料" in reloaded.prompt_summary("项目资料")

    # Add a new folder later and verify refresh picks it up
    (fake_home / "Desktop" / "季度报表").mkdir(parents=True)
    assert "季度报表" not in reloaded.prompt_summary("季度报表")
    reloaded.refresh_sync()
    assert "季度报表" in reloaded.prompt_summary("季度报表")


def test_sanitize_action_redacts_typed_text_secrets():
    assert sanitize_action_for_memory('type "my-secret-pass-123"') == "type <text>"
    assert sanitize_action_for_memory('type_into 120 340 "private message"') == "type_into 120 340 <text>"
    assert sanitize_action_for_memory('type #3 "sk-live-secret"') == "type #3 <text>"
    assert sanitize_action_for_memory("press ctrl+f") == "press ctrl+f"
    assert sanitize_action_for_memory('open "计算器"') == 'open "计算器"'
    assert sanitize_action_for_memory('say "hello"') == ""


def test_app_memory_harvests_controls_skips_passwords_and_self_heals(tmp_path):
    store = AppMemoryStore.in_data_dir(tmp_path)

    # 1. Harvest UI controls, ensuring password & sensitive labels are never stored
    added = store.record_elements(
        "剪映",
        [
            {"role": "button", "title": "导出", "x": 1150, "y": 20, "w": 80, "h": 30},
            {"role": "button", "title": "导入素材", "x": 40, "y": 80, "w": 90, "h": 32},
            {"role": "password", "title": "登录密码", "x": 500, "y": 400, "w": 200, "h": 30},
            {"role": "edit", "title": "API Key", "x": 500, "y": 450, "w": 200, "h": 30},
        ],
        frame_w=1280,
        frame_h=720,
    )
    assert added == 2
    recalled = store.recall_for_prompt(["剪映"])
    assert "导出(button@top-right)" in recalled
    assert "导入素材(button@top-left)" in recalled
    assert "登录密码" not in recalled
    assert "API Key" not in recalled

    # 2. Record working tactic + failed attempt, then verify self-healing demotion
    store.record_action_outcome("剪映", "press ctrl+e", succeeded=True, context="导出视频")
    store.record_action_outcome("剪映", "click 300 400", succeeded=False, context="无界面变化")
    recalled2 = store.recall_for_prompt([], user_text="帮我用剪映导出视频")
    assert "press ctrl+e" in recalled2
    assert "click 300 400" in recalled2

    # Simulate app update breaking old shortcut: 3 failures outweigh 1 hit -> auto-demotes to pitfalls
    store.record_action_outcome("剪映", "press ctrl+e", succeeded=False, context="新版快捷键失效")
    store.record_action_outcome("剪映", "press ctrl+e", succeeded=False, context="新版快捷键失效")
    store.record_action_outcome("剪映", "press ctrl+e", succeeded=False, context="新版快捷键失效")
    listed = store.list_learned()
    assert len(listed) == 1
    assert "press ctrl+e" not in listed[0]["top_worked"]
    assert "press ctrl+e" in listed[0]["top_pitfalls"]

    # 3. Record full failed & succeeded episodes and verify persistence across reload
    timings = [
        SimpleNamespace(raw="click 1180 35", verb="click", app_response_t=1.2, extra={"verdict": "allow"}),
        SimpleNamespace(raw='type "secret-filename"', verb="type", app_response_t=1.4, extra={"verdict": "allow"}),
        SimpleNamespace(raw="click 50 50", verb="click", app_response_t=None, extra={"verdict": "deny", "error": "blocked"}),
    ]
    assert store.record_task_attempt("剪映", "导出高清 MP4", outcome="success", timings=timings)

    reloaded = AppMemoryStore.in_data_dir(tmp_path)
    prompt_block = reloaded.recall_for_prompt(["剪映"])
    assert "click 1180 35" in prompt_block
    assert "type <text>" in prompt_block
    assert "secret-filename" not in prompt_block
    assert "click 50 50" in prompt_block

    # 4. Forget single app
    assert reloaded.forget("剪映") is True
    assert reloaded.list_learned() == []


def test_session_memory_protocol_events_and_prompt_injection(tmp_path):
    from freefall.memory import get_memory_hub

    async def _run():
        cfg = Config(data_dir=str(tmp_path), provider="fake:demo")
        ws = _FakeWS()
        s = Session(cfg, ws, host_exec=False)
        await s.create({"mode": "dry-run", "modes": ["dry-run"]})

        # Seed learned experience for Calculator
        hub = get_memory_hub(tmp_path)
        hub.apps.record_elements(
            "计算器",
            [{"role": "button", "title": "等于", "x": 300, "y": 500, "w": 60, "h": 50}],
            frame_w=400,
            frame_h=600,
        )
        hub.apps.record_action_outcome("计算器", "press enter", succeeded=True, context="算结果")

        # 1. memory.get -> emits memory.updated
        await s.receive(json.dumps({"type": "memory.get", "data": {}}))
        mem_events = [e for e in ws.sent if e["type"] == "memory.updated"]
        assert mem_events
        assert any(a["app"] == "calc" for a in mem_events[-1]["data"]["learned_apps"])

        # 2. Brain prompt automatically recalls learned app memory when mentioned in user_text
        b = s.brain(planning=True, user_text="帮我用计算器算一下")
        joined = "\n".join(b.hints)
        assert "等于(button@bottom-right)" in joined
        assert "press enter" in joined

        # 3. memory.refresh & voice command "刷新电脑记忆"
        await s.receive(json.dumps({"type": "memory.refresh", "data": {}}))
        await s.start("刷新电脑记忆")
        says = [e["data"]["text"] for e in ws.sent if e["type"] == "say"]
        assert any("已更新电脑环境记忆" in txt for txt in says)

        # 4. memory.forget clears learned app
        await s.receive(json.dumps({"type": "memory.forget", "data": {"app": "计算器"}}))
        last_mem = [e for e in ws.sent if e["type"] == "memory.updated"][-1]["data"]
        assert last_mem["learned_apps"] == []

        await s.close()

    asyncio.run(_run())

"""Tests for v0.3.4 pillars:
1. Local Windows App & Capability Mirror (app_catalog.py)
2. GPT-6.1 Terra reasoning.effort speed boost (openai_responses.py + Session.brain)
3. Seamless mixed voice + typing during Live calls (Session.receive input.text.append)
4. Windows User-Always-Wins takeover & global Esc x2 hook (Session._on_host_user_input / _on_host_kill)
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from freefall.app_catalog import AppCatalog, AppEntry
from freefall.config import Config
from freefall.providers.openai_responses import OpenAIResponses, normalize_reasoning_effort
from freefall.server.session import Session


def test_app_catalog_resolve_synonyms_and_fuzzy(tmp_path):
    entries = [
        AppEntry("计算器", "calc.exe", "exe", ("calculator", "calc", "微软计算器")),
        AppEntry("记事本", "notepad.exe", "exe", ("notepad",)),
        AppEntry("WeChat", r"C:\Apps\WeChat\WeChat.exe", "exe", ("微信", "weixin")),
        AppEntry("Visual Studio Code", r"C:\Apps\VSCode\Code.exe", "exe", ("vscode", "code")),
        AppEntry("Microsoft Store", "Microsoft.WindowsStore_8wekyb3d8bbwe!App", "aumid", ("微软商店", "store")),
    ]
    cat = AppCatalog(tmp_path / "app-catalog.json", entries=entries)

    assert cat.resolve("计算器").target == "calc.exe"
    assert cat.resolve("Calculator").target == "calc.exe"
    assert cat.resolve("calc.exe").target == "calc.exe"
    assert cat.resolve("微软计算器").target == "calc.exe"
    assert cat.resolve("微信").name == "WeChat"
    assert cat.resolve("WeChat").name == "WeChat"
    assert cat.resolve("vscode").name == "Visual Studio Code"
    assert cat.resolve("微软商店").kind == "aumid"
    assert cat.resolve("不存在的软件XYZ") is None


def test_app_catalog_disk_cache_roundtrip_and_prompt_summary(tmp_path):
    path = tmp_path / "app-catalog.json"
    entries = [
        AppEntry("计算器", "calc.exe", "exe", ("calculator", "calc")),
        AppEntry("记事本", "notepad.exe", "exe", ("notepad",)),
        AppEntry("设置", "ms-settings:", "uri", ("settings",)),
    ]
    cat = AppCatalog(path, entries=entries)
    cat._save(entries)

    reloaded = AppCatalog(path)
    assert len(reloaded.entries()) == 3
    assert reloaded.resolve("calculator").target == "calc.exe"

    summary = reloaded.prompt_summary()
    assert 'open "AppName"' in summary
    assert "计算器(calculator)" in summary
    assert "记事本(notepad)" in summary


def test_app_catalog_launch_modes(tmp_path):
    entries = [
        AppEntry("设置", "ms-settings:", "uri", ("settings",)),
        AppEntry("StoreApp", "Vendor.App_123!App", "aumid", ()),
        AppEntry("记事本", "notepad.exe", "exe", ("notepad",)),
    ]
    cat = AppCatalog(tmp_path / "app-catalog.json", entries=entries)

    with patch.object(os, "startfile", create=True) as mock_start:
        assert cat.launch("设置") is None
        mock_start.assert_called_once_with("ms-settings:")

    with patch("freefall.app_catalog.subprocess.Popen") as mock_popen:
        assert cat.launch("StoreApp") is None
        mock_popen.assert_called_once_with(["explorer.exe", r"shell:AppsFolder\Vendor.App_123!App"])

    with patch("freefall.app_catalog.subprocess.Popen") as mock_popen:
        assert cat.launch("记事本") is None
        assert mock_popen.called

    err = cat.launch("does-not-exist-app-999")
    assert err and err.startswith("open_not_found:")


def test_executor_open_reads_text_arg_not_empty_name(monkeypatch):
    import sys
    from freefall.act import executor as exec_mod
    from freefall.act.quartz import DryRunBackend
    from freefall.clock import SessionClock
    from freefall.commands import parse_line

    launched = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(exec_mod, "_open_windows_app", lambda target: launched.append(target) or None)

    ex = exec_mod.Executor(DryRunBackend(), SessionClock(), live=True)
    cmd = parse_line('open "计算器"')
    res = asyncio.run(ex.execute(cmd, None))
    assert res.error is None
    assert launched == ["计算器"]


def test_reasoning_effort_normalization_and_session_speed_mapping():
    assert normalize_reasoning_effort("gpt-6.1-terra", "low") == "low"
    assert normalize_reasoning_effort("gpt-6.1-terra", "none") == "none"
    assert normalize_reasoning_effort("gpt-6-luna", "none") == "none"
    # Sol and Astra do not accept "none"; must clamp to "low".
    assert normalize_reasoning_effort("gpt-6.2-sol", "none") == "low"
    assert normalize_reasoning_effort("gpt-6.3-astra", "none") == "low"
    assert normalize_reasoning_effort("o3", "none") == "low"
    # Non-reasoning legacy models must NOT get reasoning parameter.
    assert normalize_reasoning_effort("gpt-4o", "low") is None
    assert normalize_reasoning_effort("gpt-4.1", "none") is None

    p_default = OpenAIResponses("gpt-6.1-terra", reasoning_effort="low")
    assert p_default.reasoning_effort == "low"
    p_fast = OpenAIResponses("gpt-6.1-terra", reasoning_effort="none")
    assert p_fast.reasoning_effort == "none"

    cfg = Config(provider="openai:gpt-6.1-terra", decider="fake:low")
    s = Session(cfg, host_exec=False)
    s.model_speed = "default"
    b1 = s.brain()
    assert getattr(b1.provider, "reasoning_effort", None) == "low"

    s.model_speed = "fastest"
    b2 = s.brain()
    assert getattr(b2.provider, "reasoning_effort", None) == "none"


def test_live_mixed_voice_and_typing():
    async def _run():
        ws = MagicMock()
        sent = []

        async def _send(raw):
            sent.append(json.loads(raw))

        ws.send = AsyncMock(side_effect=_send)
        cfg = Config(provider="fake:demo", decider="fake:low")
        s = Session(cfg, ws=ws, host_exec=True)
        await s.create({"modes": ["dry-run", "drive"], "drive_consent": True, "mode": "drive", "displays": []})

        fake_backend = SimpleNamespace(name="openai-realtime:gpt-realtime-2.1", send_text=AsyncMock())
        fake_live = SimpleNamespace(
            backend=fake_backend,
            cancel_tools=MagicMock(),
            close=AsyncMock(),
        )
        s.live = fake_live

        # 1. Normal mid-call typed steering goes straight into Live backend.
        await s.receive(json.dumps({"type": "input.text.append", "data": {"text": "把左边的也加上"}}))
        fake_backend.send_text.assert_awaited_once_with("把左边的也加上")
        assert any(
            ev["type"] == "live.transcript" and ev["data"].get("role") == "user" and ev["data"].get("text") == "把左边的也加上"
            for ev in sent
        )

        # 2. Spoken/typed stop word ends the active Live call immediately.
        await s.receive(json.dumps({"type": "input.text.append", "data": {"text": "停止"}}))
        assert s.live is None
        fake_live.close.assert_awaited_once()
        await s.close()

    asyncio.run(_run())


def test_user_always_wins_takeover_and_global_kill():
    async def _run():
        ws = MagicMock()
        sent = []

        async def _send(raw):
            sent.append(json.loads(raw))

        ws.send = AsyncMock(side_effect=_send)
        cfg = Config(provider="fake:demo", decider="fake:low")
        s = Session(cfg, ws=ws, host_exec=True)
        s._loop = asyncio.get_running_loop()

        # Simulate an active background task
        blocker = asyncio.Event()
        s.job = asyncio.create_task(blocker.wait())

        # During grace period (< 0.65s), user click should NOT cancel their own freshly submitted task.
        s._task_started_mono = time.monotonic()
        s._on_host_user_input("mouse_down")
        await asyncio.sleep(0.05)
        assert not s.job.done()

        # Passive mouse_move should not trigger false takeover either.
        s._task_started_mono = time.monotonic() - 2.0
        s._on_host_user_input("mouse_move")
        await asyncio.sleep(0.05)
        assert not s.job.done()

        # After grace period, real click/key triggers immediate takeover!
        s._on_host_user_input("mouse_down")
        await asyncio.sleep(0.05)
        assert s.job.done()
        assert any(ev["type"] == "say" and "让路" in ev["data"].get("text", "") for ev in sent)

        # Global Esc x2 stops both job and Live session.
        s.job = asyncio.create_task(blocker.wait())
        fake_live = SimpleNamespace(
            backend=SimpleNamespace(name="openai-realtime:gpt-realtime-2.1"),
            cancel_tools=MagicMock(),
            close=AsyncMock(),
        )
        s.live = fake_live
        s._on_host_kill()
        await asyncio.sleep(0.05)
        assert s.job.done()
        assert s.live is None
        assert any(ev["type"] == "say" and "急停" in ev["data"].get("text", "") for ev in sent)
        await s.close()

    asyncio.run(_run())


def test_build_delta_release_packages_only_changed_files_and_removed_list(tmp_path):
    import importlib.util
    from pathlib import Path
    import zipfile

    script = Path(__file__).resolve().parents[1] / "scripts" / "build_delta_release.py"
    spec = importlib.util.spec_from_file_location("build_delta_release", script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Simulate v0.3.7 installed tree
    v1_root = tmp_path / "v1"
    v1_res = v1_root / "resources"
    (v1_res / "brain" / "_internal").mkdir(parents=True)
    (v1_res / "brain" / "app_src" / "freefall").mkdir(parents=True)
    v1_exe = v1_root / "voxpilot-desktop.exe"
    v1_exe.write_bytes(b"exe-same-bytes")
    (v1_res / "brain" / "_internal" / "python312.dll").write_bytes(b"big-runtime-unchanged")
    (v1_res / "brain" / "app_src" / "freefall" / "executor.py").write_text("v1", encoding="utf-8")
    (v1_res / "brain" / "app_src" / "freefall" / "obsolete.py").write_text("old", encoding="utf-8")

    files_v1 = mod.collect_app_files(v1_exe, v1_res)
    manifest_v1 = mod.build_manifest("0.3.7", files_v1)
    assert "voxpilot-desktop.exe" in manifest_v1["files"]
    assert "resources/brain/_internal/python312.dll" in manifest_v1["files"]

    # Simulate v0.3.8 where ONLY executor.py changed and obsolete.py was deleted
    v2_root = tmp_path / "v2"
    v2_res = v2_root / "resources"
    (v2_res / "brain" / "_internal").mkdir(parents=True)
    (v2_res / "brain" / "app_src" / "freefall").mkdir(parents=True)
    v2_exe = v2_root / "voxpilot-desktop.exe"
    v2_exe.write_bytes(b"exe-same-bytes")
    (v2_res / "brain" / "_internal" / "python312.dll").write_bytes(b"big-runtime-unchanged")
    (v2_res / "brain" / "app_src" / "freefall" / "executor.py").write_text("v2-fixed", encoding="utf-8")

    files_v2 = mod.collect_app_files(v2_exe, v2_res)
    manifest_v2 = mod.build_manifest("0.3.8", files_v2)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    delta_zip = mod.build_delta_zip(manifest_v1, manifest_v2, files_v2, out_dir)
    assert delta_zip is not None
    assert delta_zip.name == "VoxPilot_delta_from_0.3.7_to_0.3.8.zip"

    with zipfile.ZipFile(delta_zip, "r") as zf:
        names = set(zf.namelist())
        assert names == {
            "delta-meta.json",
            "files/resources/brain/app_src/freefall/executor.py",
        }
        meta = json.loads(zf.read("delta-meta.json").decode("utf-8"))
        assert meta["from_version"] == "0.3.7"
        assert meta["to_version"] == "0.3.8"
        assert list(meta["files"].keys()) == ["resources/brain/app_src/freefall/executor.py"]
        assert meta["removed"] == ["resources/brain/app_src/freefall/obsolete.py"]


def test_brain_loop_guard_halts_after_three_unchanged_clicks():
    from freefall.act.backend import DryRunBackend
    from freefall.act.executor import Executor
    from freefall.brain.loop import Brain, BrainConfig
    from freefall.clock import SessionClock
    from freefall.providers.fake import FakeProvider
    from freefall.safety.gate import SafetyGate
    from freefall.types import Frame

    class StaticRing:
        def __init__(self, frame: Frame, *, change_every_time: bool = False):
            self._frame = frame
            self._change = change_every_time

        def latest(self, n: int = 1):
            return [self._frame]

        def newest(self):
            return self._frame

        async def wait_first(self, timeout: float = 5):
            return self._frame

        async def wait_change_after(self, t: float, timeout: float):
            if self._change:
                return Frame(jpeg=self._frame.jpeg, width=1280, height=720, t=t + 0.01, seq=self._frame.seq + 1)
            return None  # Screen never changes!

    async def _run():
        clock = SessionClock()
        frame = Frame(jpeg=b"\xff\xd8\xff\xd9", width=1280, height=720, t=0.0, seq=1)
        # Case 1: 3 consecutive unchanged clicks on the same spot -> must auto-halt on turn 3
        provider = FakeProvider(
            script=[
                "click 400 300\n",
                "click 402 301\n",
                "click 399 299\n",
                "click 400 300\n",
                'done "never reached"\n',
            ]
        )
        brain = Brain(
            provider=provider,
            decider=None,
            ring=StaticRing(frame, change_every_time=False),
            executor=Executor(DryRunBackend(), clock, live=False),
            gate=SafetyGate(),
            clock=clock,
            config=BrainConfig(
                dry_run=False,
                max_turns=6,
                app_response_timeout_s=0.02,
                verify_done=False,
                early_done_threshold=None,
                replan_check=False,
                loop_guard_limit=3,
            ),
            printer=lambda _msg: None,
        )
        res = await brain.run("点击无响应按钮")
        assert res.status == "stopped"
        assert res.turns == 3
        assert brain._loop_guard_reason is not None
        assert "3" in brain._loop_guard_reason

        # Case 2: clicking same spot when screen DOES change (e.g. "Next" button) -> must succeed!
        provider2 = FakeProvider(
            script=[
                "click 400 300\n",
                "click 400 300\n",
                "click 400 300\n",
                'done "all 3 clicks succeeded"\n',
            ]
        )
        brain2 = Brain(
            provider=provider2,
            decider=None,
            ring=StaticRing(frame, change_every_time=True),
            executor=Executor(DryRunBackend(), clock, live=False),
            gate=SafetyGate(),
            clock=clock,
            config=BrainConfig(
                dry_run=False,
                max_turns=6,
                app_response_timeout_s=0.02,
                verify_done=False,
                early_done_threshold=None,
                replan_check=False,
                loop_guard_limit=3,
            ),
            printer=lambda _msg: None,
        )
        res2 = await brain2.run("连点三次下一页")
        assert res2.status == "done"
        assert brain2._loop_guard_reason is None

    asyncio.run(_run())



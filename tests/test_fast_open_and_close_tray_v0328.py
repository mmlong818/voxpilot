"""Offline regression tests for v0.3.28:
1. Reliable App-First discovery & launch (schema-upgrade rescan, UninstallString + bin/ subdir
   exe extraction, brand/core-token fuzzy matching, Windows exe cwd launch).
2. Instant 0ms close & tray/background app quit (page/tab, expanded window, named app,
   tray-resident fallback, force tray quit, and strict system/VoxPilot process protection).
"""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from freefall import instant
from freefall.act.win_apps import (
    RunningProcess,
    RunningWindow,
    close_windows_target,
    is_protected_process,
)
from freefall.app_catalog import (
    CATALOG_SCHEMA_VERSION,
    AppCatalog,
    AppEntry,
    _extract_exe_from_uninstall,
)
from freefall.commands import GUIDE_VERBS, Command, parse_line
from freefall.fuzzy_match import fuzzy_score
from freefall.memory import UserHabitStore
from freefall.safety.gate import SafetyGate


def test_brand_and_core_token_fuzzy_matching() -> None:
    # Matches NetDragon / versioned / client variants of 99U
    assert fuzzy_score("网龙九十九游", "NetDragon 99U") >= 0.85
    assert fuzzy_score("网龙99游", "NetDragon 99U 客户端") >= 0.85
    assert fuzzy_score("网龙九十九游", "99U") >= 0.85
    assert fuzzy_score("网龙99游", "99U办公 3.2.1") >= 0.85
    # Still strictly rejects conflicting digits
    assert fuzzy_score("网龙99游", "网龙88U") == 0.0
    assert fuzzy_score("360浏览器", "163邮箱") == 0.0


def test_extract_exe_from_uninstall_nested_bin_and_uninstall_string(tmp_path: Path) -> None:
    app_root = tmp_path / "NetDragon99U"
    bin_dir = app_root / "bin"
    bin_dir.mkdir(parents=True)
    real_exe = bin_dir / "99U.exe"
    real_exe.write_bytes(b"MZ")
    uninst_exe = app_root / "uninst.exe"
    uninst_exe.write_bytes(b"MZ")
    ico_file = app_root / "app.ico"
    ico_file.write_bytes(b"ICO")

    # Case 1: DisplayIcon is .ico, InstallLocation blank, UninstallString points to uninst.exe -> finds bin/99U.exe!
    found = _extract_exe_from_uninstall(
        str(ico_file),
        "",
        "网龙99U",
        f'"{uninst_exe}" /S',
    )
    assert found == str(real_exe)


def test_app_catalog_schema_upgrade_forces_rescan_and_sets_exe_cwd(tmp_path: Path, monkeypatch) -> None:
    cat_path = tmp_path / "app-catalog.json"
    # Simulate an old v1 cache written 5 seconds ago from v0.3.26
    cat_path.write_text(
        json.dumps(
            {
                "version": 1,
                "updated_at": time.time() - 5.0,
                "apps": [{"name": "计算器", "target": "calc.exe", "kind": "exe", "aliases": []}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    cat = AppCatalog(cat_path)
    assert cat.needs_schema_upgrade() is True

    # After apply_scanned, schema version upgrades to CATALOG_SCHEMA_VERSION
    exe_dir = tmp_path / "99UApp"
    exe_dir.mkdir()
    exe_file = exe_dir / "99U.exe"
    exe_file.write_bytes(b"MZ")
    cat.apply_scanned([AppEntry("网龙99U", str(exe_file), "exe", ("99u",))], save=True)
    assert cat.needs_schema_upgrade() is False
    reloaded = AppCatalog(cat_path)
    assert reloaded.needs_schema_upgrade() is False
    assert json.loads(cat_path.read_text(encoding="utf-8"))["version"] == CATALOG_SCHEMA_VERSION

    # Launching .exe passes cwd=str(exe_file.parent) so sibling DLLs/configs always load cleanly!
    calls: list[tuple[list[str], str | None]] = []

    def _fake_popen(args, **kwargs):
        calls.append((list(args), kwargs.get("cwd")))
        return MagicMock()

    monkeypatch.setattr(subprocess, "Popen", _fake_popen)
    err, entry = reloaded.launch_resolved("网龙九十九游")
    assert err is None
    assert entry is not None and entry.name == "网龙99U"
    assert calls == [([str(exe_file)], str(exe_dir))]


def test_commands_parse_close_and_quit_and_safety_gate_protects_system_processes() -> None:
    c1 = parse_line("close")
    assert isinstance(c1, Command) and c1.verb == "close" and c1.args == {"text": "window", "force": False}

    c2 = parse_line("quit")
    assert isinstance(c2, Command) and c2.verb == "close" and c2.args == {"text": "current", "force": True}

    c3 = parse_line('close "tab"')
    assert isinstance(c3, Command) and c3.verb == "close" and c3.args == {"text": "tab", "force": False}

    c4 = parse_line('quit "微信"')
    assert isinstance(c4, Command) and c4.verb == "close" and c4.args == {"text": "微信", "force": True}

    c5 = parse_line('close "网龙99U" force')
    assert isinstance(c5, Command) and c5.verb == "close" and c5.args == {"text": "网龙99U", "force": True}

    # Guide mode never closes anything
    assert "close" not in GUIDE_VERBS

    # SafetyGate hard-denies protected Windows system processes & VoxPilot itself
    gate = SafetyGate()
    for bad in ("explorer.exe", "svchost.exe", "winlogon.exe", "voxpilot", "voxpilot-brain.exe"):
        v = gate.rule_check(parse_line(f'quit "{bad}"'))
        assert v is not None and v.action == "deny", f"expected deny for {bad}"
        assert is_protected_process(bad) is True

    # Normal user apps pass rule_check immediately without blocking
    assert gate.rule_check(parse_line('close "window"')) is None
    assert gate.rule_check(parse_line('close "tab"')) is None
    assert gate.rule_check(parse_line('quit "微信"')) is None
    assert gate.rule_check(parse_line('quit "网龙99U"')) is None


@pytest.mark.parametrize(
    ("phrase", "expected_kind", "expected_text", "expected_force"),
    [
        ("关闭页面", "close", "tab", False),
        ("退出页面", "close", "tab", False),
        ("把当前网页关掉", "close", "tab", False),
        ("关闭", "close", "window", False),
        ("关掉", "close", "window", False),
        ("退出", "close", "window", False),
        ("关闭当前窗口", "close", "window", False),
        ("退出当前软件", "close", "window", False),
        ("彻底退出", "close", "current", True),
        ("彻底关闭", "close", "current", True),
        ("关闭微信", "close", "微信", False),
        ("退出网龙99游", "close", "网龙99游", False),
        ("把网龙九十九游关掉", "close", "网龙九十九游", False),
        ("彻底退出微信", "close", "微信", True),
        ("把右下角的微信关掉", "close", "微信", True),
        ("关掉后台的网龙99游", "close", "网龙99游", True),
        ("退出托盘里的99U", "close", "99U", True),
        ("结束微信进程", "close", "微信", True),
        ("close page", "close", "tab", False),
        ("close window", "close", "window", False),
        ("quit WeChat", "close", "WeChat", True),
        ("打开我的网龙99游", "open", "网龙99游", False),
        ("打开一下网龙九十九游", "open", "网龙九十九游", False),
    ],
)
def test_instant_matches_close_quit_and_possessive_open(
    phrase: str,
    expected_kind: str,
    expected_text: str,
    expected_force: bool,
) -> None:
    intent = instant.match(phrase)
    assert intent is not None, f"failed to match {phrase!r}"
    assert intent.kind == expected_kind
    assert intent.text == expected_text
    assert intent.force == expected_force
    lines = instant.plan(intent, 1280, 720)
    assert lines
    parsed = parse_line(lines[0])
    assert isinstance(parsed, Command)


def test_close_windows_target_expanded_vs_tray_resident(tmp_path: Path) -> None:
    catalog = AppCatalog(
        tmp_path / "app-catalog.json",
        entries=[
            AppEntry("网龙99U", r"D:\NetDragon\99U\99U.exe", "exe", ("99u",)),
            AppEntry("微信", r"D:\WeChat\WeChat.exe", "exe", ("wechat",)),
        ],
    )
    habits = UserHabitStore.in_data_dir(tmp_path)
    habits.record_app_use("网龙99U", spoken_query="网龙九十九游")

    # 1. Close tab -> tab_closer
    tab_called: list[bool] = []
    err, msg = close_windows_target("tab", tab_closer=lambda: (tab_called.append(True) or True))
    assert err is None and tab_called == [True] and "页面" in msg

    # 2. Close expanded foreground window -> WM_CLOSE (never kills process)
    closed_hwnds: list[int] = []
    killed: list[str] = []
    err, msg = close_windows_target(
        "window",
        fg_provider=lambda: {"hwnd": 4242, "app": "notepad", "title": "无标题 - 记事本", "is_self": False},
        wm_closer=lambda h: (closed_hwnds.append(h) or True),
        process_killer=lambda exe, f: (killed.append(exe) or True),
    )
    assert err is None and closed_hwnds == [4242] and killed == []

    # 3. Named app currently expanded on screen ("关闭网龙九十九游", force_tray=False) -> WM_CLOSE only
    closed_hwnds.clear()
    killed.clear()
    err, msg = close_windows_target(
        "网龙九十九游",
        force_tray=False,
        catalog=catalog,
        habit_store=habits,
        window_lister=lambda: [RunningWindow(hwnd=9901, pid=500, exe_name="99U.exe", title="网龙99U", visible=True)],
        process_lister=lambda: [RunningProcess(pid=500, exe_name="99U.exe")],
        wm_closer=lambda h: (closed_hwnds.append(h) or True),
        process_killer=lambda exe, f: (killed.append(exe) or True),
        grace_s=0.0,
    )
    assert err is None and closed_hwnds == [9901] and killed == []

    # 4. Named app ONLY resident in bottom-right tray (NO visible window!) -> auto-quits tray process!
    closed_hwnds.clear()
    killed.clear()
    err, msg = close_windows_target(
        "网龙九十九游",
        force_tray=False,
        catalog=catalog,
        habit_store=habits,
        window_lister=lambda: [],  # minimized to tray -> no visible top-level window!
        process_lister=lambda: [RunningProcess(pid=500, exe_name="99U.exe")],
        wm_closer=lambda h: (closed_hwnds.append(h) or True),
        process_killer=lambda exe, f: (killed.append(exe) or True),
        grace_s=0.0,
    )
    assert err is None and closed_hwnds == [] and killed == ["99U.exe"] and "托盘" in msg

    # 5. Force/tray quit ("把右下角的微信关掉", force_tray=True) -> closes visible window AND quits tray process!
    closed_hwnds.clear()
    killed.clear()
    err, msg = close_windows_target(
        "微信",
        force_tray=True,
        catalog=catalog,
        habit_store=habits,
        window_lister=lambda: [RunningWindow(hwnd=8801, pid=600, exe_name="WeChat.exe", title="微信", visible=True)],
        process_lister=lambda: [RunningProcess(pid=600, exe_name="WeChat.exe")],
        wm_closer=lambda h: (closed_hwnds.append(h) or True),
        process_killer=lambda exe, f: (killed.append(exe) or True),
        grace_s=0.0,
    )
    assert err is None and closed_hwnds == [8801] and killed == ["WeChat.exe"] and "彻底退出" in msg

    # 6. Protected system process is strictly blocked
    err, _ = close_windows_target("explorer.exe", force_tray=True)
    assert err is not None and err.startswith("protected_process:")

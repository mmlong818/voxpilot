"""Offline regression tests for v0.3.27 Two-System Local Intelligence.

Covers:
- System 1 (Machine Inventory & Change Tracking):
  * Chinese numeral -> Arabic conversion (place-value & digit-by-digit) + phonetic folding
  * "网龙九十九游" / "网龙玖拾玖游" / "网龙九九游" / "网龙99游" -> resolves to local "网龙99U"
  * Digit conflict guard ("360" never matches "163") & everyday phrase guard ("一下"/"一个")
  * Windows Uninstall Registry exe extraction (DisplayIcon `,0` stripping, skipping unins*.exe)
  * AppCatalog diff tracking (added / removed apps persisted across reload)
  * Tier-2 Browser Bookmarks indexer (sanitizing sensitive query tokens, on-demand fallback only)
- System 2 (Personal Habit & Usage Memory):
  * Recording frequent apps, frequent sites, and learned spoken aliases
  * Tier-0 instant recall from Habit Memory before Tier-1/Tier-2
  * 3.5-hour idle background refresh check & unified MemoryHub snapshot
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from freefall.app_catalog import (
    AppCatalog,
    AppEntry,
    _extract_exe_from_uninstall,
    extract_target_phrase,
)
from freefall.bookmarks import BookmarkEntry, BookmarkIndex, parse_chromium_bookmarks_file, sanitize_bookmark_url
from freefall.fuzzy_match import cn_numerals_to_arabic, fuzzy_score, normalize_entity, phonetic_fold
from freefall.memory import IDLE_REFRESH_INTERVAL_S, MemoryHub, UserHabitStore


def test_chinese_numerals_and_phonetic_matching() -> None:
    assert cn_numerals_to_arabic("网龙九十九游") == "网龙99游"
    assert cn_numerals_to_arabic("网龙玖拾玖游") == "网龙99游"
    assert cn_numerals_to_arabic("网龙九九游") == "网龙99游"
    assert cn_numerals_to_arabic("三百六十安全浏览器") == "360安全浏览器"
    assert cn_numerals_to_arabic("三六零安全浏览器") == "360安全浏览器"
    assert cn_numerals_to_arabic("网易幺六三邮箱") == "网易163邮箱"
    # Everyday Chinese phrases must NOT be mangled into digits
    assert cn_numerals_to_arabic("帮我点一下这个") == "帮我点一下这个"
    assert cn_numerals_to_arabic("打开一个文档") == "打开一个文档"

    # Phonetic homophone folding bridges "99游" <-> "99u"
    assert phonetic_fold("网龙九十九游") == phonetic_fold("网龙99U")
    assert fuzzy_score("网龙九十九游", "网龙99U") >= 0.95
    assert fuzzy_score("网龙玖拾玖游", "网龙99U") >= 0.95
    assert fuzzy_score("网龙九九游", "网龙99U") >= 0.95
    assert fuzzy_score("网龙99游", "网龙99U") >= 0.95

    # Digit conflict guard: unrelated numbered apps must never cross-match
    assert fuzzy_score("360浏览器", "163邮箱") == 0.0
    assert fuzzy_score("网龙99游", "网龙88U") == 0.0


def test_app_catalog_fuzzy_resolves_local_app_before_web(tmp_path: Path) -> None:
    catalog = AppCatalog(
        tmp_path / "app-catalog.json",
        entries=[
            AppEntry("Microsoft Edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "exe", ("edge",)),
            AppEntry("网龙99U", r"D:\Program Files\NetDragon\99U\99U.exe", "exe", ("99u",)),
            AppEntry("360安全浏览器", r"D:\360se\360se.exe", "exe", ("360se",)),
            AppEntry("网易163邮箱大师", r"D:\MailMaster\mailmaster.exe", "exe", ("mailmaster",)),
        ],
    )
    for spoken in ("网龙99游", "网龙九十九游", "网龙玖拾玖游", "网龙九九游", "网龙99u"):
        ent = catalog.resolve(spoken)
        assert ent is not None, f"failed to resolve {spoken}"
        assert ent.name == "网龙99U"

    assert catalog.resolve("三六零安全浏览器").name == "360安全浏览器"
    assert catalog.resolve("三百六十安全浏览器").name == "360安全浏览器"

    # Request hint MUST choose local app "网龙99U" instead of sending user to browser
    hint = catalog.request_resolution_hint("帮我打开网龙九十九游")
    assert hint is not None
    assert "网龙99U" in hint
    assert "DO NOT search for it in a web browser" in hint


def test_extract_target_phrase() -> None:
    assert extract_target_phrase("打开网龙九十九游") == "网龙九十九游"
    assert extract_target_phrase("帮我启动一下网龙99游，然后登录") == "网龙99游"
    assert extract_target_phrase("请打开我的 360浏览器 软件吧") == "360浏览器"


def test_extract_exe_from_uninstall_registry_values(tmp_path: Path) -> None:
    app_dir = tmp_path / "NetDragon99U"
    app_dir.mkdir()
    exe = app_dir / "99U.exe"
    exe.write_bytes(b"MZ")
    uninst = app_dir / "unins000.exe"
    uninst.write_bytes(b"MZ")

    # DisplayIcon with quoted path and ",0" resource index
    found = _extract_exe_from_uninstall(f'"{exe}",0', "", "网龙99U")
    assert found == str(exe)

    # DisplayIcon pointing to uninstaller -> skip it and pick real exe from InstallLocation
    found2 = _extract_exe_from_uninstall(f'"{uninst}",0', str(app_dir), "网龙99U")
    assert found2 == str(exe)


def test_app_catalog_tracks_added_and_removed_diffs(tmp_path: Path) -> None:
    path = tmp_path / "app-catalog.json"
    cat = AppCatalog(path, entries=[])
    first = [
        AppEntry("计算器", "calc.exe", "exe"),
        AppEntry("记事本", "notepad.exe", "exe"),
    ]
    # Initial baseline scan shouldn't report every pre-existing app as "newly installed"
    diff1 = cat.apply_scanned(first, save=True)
    assert diff1["added"] == []
    assert diff1["removed"] == []

    # Second scan: 网龙99U installed, 记事本 removed
    second = [
        AppEntry("计算器", "calc.exe", "exe"),
        AppEntry("网龙99U", r"D:\99U\99U.exe", "exe"),
    ]
    diff2 = cat.apply_scanned(second, save=True)
    assert diff2["added"] == ["网龙99U"]
    assert diff2["removed"] == ["记事本"]

    # Reload from disk and verify recent_changes persisted
    reloaded = AppCatalog(path)
    rc = reloaded.recent_changes()
    assert rc["added"] == ["网龙99U"]
    assert rc["removed"] == ["记事本"]
    assert rc["changed_at"] > 0


def test_bookmarks_tier2_fallback_and_url_sanitization(tmp_path: Path) -> None:
    # Sensitive query params must be stripped; non-http(s) rejected
    assert sanitize_bookmark_url("javascript:alert(1)") is None
    assert sanitize_bookmark_url("https://oa.nd.com/home?token=SECRET123&uid=1") == "https://oa.nd.com/home"
    assert sanitize_bookmark_url("https://www.bilibili.com/video/BV123") == "https://www.bilibili.com/video/BV123"

    bm_file = tmp_path / "Bookmarks"
    bm_file.write_text(
        json.dumps(
            {
                "roots": {
                    "bookmark_bar": {
                        "type": "folder",
                        "name": "书签栏",
                        "children": [
                            {"type": "url", "name": "公司内部审批系统", "url": "https://oa.example.com/approve?auth=abc"},
                            {"type": "url", "name": "哔哩哔哩弹幕网", "url": "https://www.bilibili.com/"},
                        ],
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    parsed = parse_chromium_bookmarks_file(bm_file, "Microsoft Edge")
    assert len(parsed) == 2
    assert parsed[0].url == "https://oa.example.com/approve"

    bm_index = BookmarkIndex(tmp_path / "bookmarks-index.json", entries=parsed)
    catalog = AppCatalog(
        tmp_path / "app-catalog.json",
        entries=[
            AppEntry("Microsoft Edge", "msedge.exe", "exe", ("edge",)),
            AppEntry("网龙99U", r"D:\99U\99U.exe", "exe"),
        ],
    )

    # Local app ALWAYS beats bookmark
    hint_app = catalog.request_resolution_hint("打开网龙九十九游", bookmark_index=bm_index)
    assert hint_app is not None and "网龙99U" in hint_app and "BOOKMARK FALLBACK" not in hint_app

    # When NO local app matches, Tier-2 bookmark fallback triggers with clean URL
    hint_bm = catalog.request_resolution_hint("打开公司内部审批系统", bookmark_index=bm_index)
    assert hint_bm is not None
    assert "BOOKMARK FALLBACK (TIER-2)" in hint_bm
    assert "https://oa.example.com/approve" in hint_bm
    assert "auth=abc" not in hint_bm


def test_system2_habit_memory_instant_recall_and_persistence(tmp_path: Path) -> None:
    store = UserHabitStore.in_data_dir(tmp_path)
    assert store.record_app_use("网龙99U", spoken_query="网龙九十九游", action_hint="open 网龙99U")
    assert store.record_app_use("网龙99U", spoken_query="网龙99游")
    assert store.record_site_use("哔哩哔哩", "https://www.bilibili.com/?token=secret", spoken_query="B站")
    # Sensitive labels are refused
    assert not store.record_app_use("银行支付密码管理器")

    # Reload from disk
    reloaded = UserHabitStore.in_data_dir(tmp_path)
    assert reloaded.app_use_count("网龙99U") == 2
    assert reloaded.lookup_app_alias("网龙九十九游") == "网龙99U"
    assert reloaded.lookup_app_alias("网龙99游") == "网龙99U"

    recalled_site = reloaded.recall_target("B站", kind="site")
    assert recalled_site is not None
    assert recalled_site.target == "https://www.bilibili.com/"

    # Tier-0 Habit Memory instant recall fires FIRST in AppCatalog.request_resolution_hint
    catalog = AppCatalog(
        tmp_path / "app-catalog.json",
        entries=[
            AppEntry("Microsoft Edge", "msedge.exe", "exe", ("edge",)),
            AppEntry("网龙99U", r"D:\99U\99U.exe", "exe"),
        ],
    )
    hint = catalog.request_resolution_hint("帮我打开网龙九十九游", habit_store=reloaded)
    assert hint is not None
    assert "USER HABIT MEMORY (INSTANT RECALL)" in hint
    assert "网龙99U" in hint

    summary = reloaded.prompt_summary()
    assert "网龙99U" in summary
    assert "×2" in summary


def test_memory_hub_idle_refresh_and_two_system_snapshot(tmp_path: Path) -> None:
    hub = MemoryHub(tmp_path)
    assert hub.needs_idle_refresh() is True

    # Simulate a fresh environment scan
    hub.atlas._updated_at = time.time()
    assert hub.needs_idle_refresh(interval_s=IDLE_REFRESH_INTERVAL_S) is False

    # Simulate 4 hours passing -> needs idle background refresh
    hub.atlas._updated_at = time.time() - (4.0 * 3600.0)
    assert hub.needs_idle_refresh(interval_s=IDLE_REFRESH_INTERVAL_S) is True

    hub.habits.record_app_use("网龙99U", spoken_query="网龙99游")
    snap = hub.snapshot()
    assert snap["auto_refresh_hours"] == 3.5
    assert "bookmarks_count" in snap
    assert "recent_added_apps" in snap
    assert "recent_removed_apps" in snap
    assert len(snap["frequent_apps"]) == 1
    assert snap["frequent_apps"][0]["name"] == "网龙99U"

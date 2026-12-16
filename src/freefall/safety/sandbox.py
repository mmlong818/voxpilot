"""Soft-sandbox helpers for VoxPilot:

1. App Cage (专注单软件锁笼):
   Restricts live OS actions (clicks, typing, shortcuts, app launches) strictly
   to a single user-selected application window (e.g. Edge, Chrome, Notepad,
   Calculator). If focus shifts to another window, VoxPilot halts before
   injecting any event instead of touching unrelated apps or files.

2. Clean Browser Profile (AI 专属干净浏览器分身):
   Launches Microsoft Edge or Google Chrome with an isolated `--user-data-dir`
   under `%LOCALAPPDATA%/VoxPilot/CleanBrowserProfile` so AI web browsing
   starts with ZERO personal cookies, saved passwords, bookmarks, or autofill.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

_APP_ALIAS_GROUPS: tuple[frozenset[str], ...] = (
    frozenset({"edge", "msedge", "microsoft edge", "浏览器", "微软浏览器", "干净浏览器", "沙箱浏览器"}),
    frozenset({"chrome", "google chrome", "谷歌浏览器", "谷歌"}),
    frozenset({"firefox", "火狐", "火狐浏览器"}),
    frozenset({"brave"}),
    frozenset({"notepad", "记事本"}),
    frozenset({"calc", "calculator", "calculatorapp", "计算器"}),
    frozenset({"mspaint", "paint", "画图"}),
    frozenset({"wechat", "weixin", "微信"}),
    frozenset({"wxwork", "企业微信", "企微"}),
    frozenset({"dingtalk", "钉钉"}),
    frozenset({"feishu", "lark", "飞书"}),
    frozenset({"qq", "腾讯qq"}),
    frozenset({"explorer", "资源管理器", "文件资源管理器", "文件夹"}),
    frozenset({"word", "winword", "wps", "wps文字"}),
    frozenset({"excel", "et", "wps表格"}),
    frozenset({"powerpoint", "powerpnt", "ppt", "wpp", "wps演示"}),
    frozenset({"wt", "windowsterminal", "终端", "powershell", "pwsh", "cmd"}),
    frozenset({"code", "vscode", "visual studio code"}),
)

_BROWSER_TOKENS = frozenset({
    "edge", "msedge", "microsoft edge", "chrome", "google chrome",
    "firefox", "brave", "浏览器", "谷歌浏览器", "微软浏览器", "火狐",
    "干净浏览器", "沙箱浏览器", "clean browser", "sandbox browser",
})

CLEAN_BROWSER_ALIASES = frozenset({
    "干净浏览器",
    "沙箱浏览器",
    "独立浏览器",
    "ai浏览器",
    "ai 浏览器",
    "clean browser",
    "sandbox browser",
    "isolated browser",
})


def _norm(name: str | None) -> str:
    s = (name or "").strip().lower()
    for suffix in (".exe", ".app", ".lnk"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
    return s


def _expand_aliases(norm_name: str) -> set[str]:
    out = {norm_name}
    for group in _APP_ALIAS_GROUPS:
        if norm_name in group:
            out.update(group)
    return out


def is_browser_cage(allowed_app: str) -> bool:
    """Return True when the active App Cage targets a web browser."""
    n = _norm(allowed_app)
    return bool(n) and (n in _BROWSER_TOKENS or bool(_expand_aliases(n) & _BROWSER_TOKENS))


def app_matches_cage(allowed_app: str, active_app: str | None) -> bool:
    """Return True when `active_app` is permitted under the `allowed_app` soft-sandbox cage."""
    allowed_n = _norm(allowed_app)
    if not allowed_n:
        return True
    active_n = _norm(active_app)
    if not active_n:
        return False
    allowed_set = _expand_aliases(allowed_n)
    active_set = _expand_aliases(active_n)
    if allowed_set & active_set:
        return True
    for a in allowed_set:
        if len(a) >= 2 and (a in active_n or active_n in a):
            return True
    return False


def clean_browser_profile_dir() -> Path:
    """Dedicated isolated browser user-data directory for AI browsing."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
        return base / "VoxPilot" / "CleanBrowserProfile"
    return Path.home() / ".voxpilot" / "clean-browser-profile"


def find_browser_binary(preferred: str = "auto") -> tuple[str, Path] | None:
    """Locate Edge or Chrome executable on Windows (or PATH on other OSes)."""
    pref = (preferred or "auto").strip().lower()
    order = ("chrome", "edge") if pref in {"chrome", "google chrome"} else ("edge", "chrome")

    candidates: dict[str, list[Path]] = {"edge": [], "chrome": []}
    if sys.platform == "win32":
        roots = [
            os.environ.get("ProgramFiles(x86)"),
            os.environ.get("ProgramFiles"),
            os.environ.get("LOCALAPPDATA"),
        ]
        for r in roots:
            if not r:
                continue
            p = Path(r)
            candidates["edge"].append(p / "Microsoft" / "Edge" / "Application" / "msedge.exe")
            candidates["chrome"].append(p / "Google" / "Chrome" / "Application" / "chrome.exe")

    which_names = {
        "edge": ("msedge.exe", "msedge", "microsoft-edge"),
        "chrome": ("chrome.exe", "google-chrome", "chromium", "chromium-browser"),
    }

    for kind in order:
        for cand in candidates[kind]:
            if cand.is_file():
                return kind, cand
        for exe in which_names[kind]:
            found = shutil.which(exe)
            if found:
                return kind, Path(found)
    return None


def launch_clean_browser(url: str = "", browser: str = "auto") -> tuple[str, str | None]:
    """Launch an isolated Edge/Chrome window with a clean profile directory.

    Returns `(browser_kind, error_or_none)`.
    """
    found = find_browser_binary(browser)
    if found is None:
        return "", "未找到 Microsoft Edge 或 Google Chrome 浏览器，无法启动干净浏览器分身。"
    kind, binary = found
    profile = clean_browser_profile_dir()
    profile.mkdir(parents=True, exist_ok=True)
    args = [
        str(binary),
        f"--user-data-dir={profile}",
        "--remote-debugging-port=9222",
        "--remote-debugging-address=127.0.0.1",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
    ]
    if url.strip():
        from ..instant import safe_open_url

        safe = safe_open_url(url.strip())
        if safe:
            args.append(safe)
    try:
        subprocess.Popen(args)
        return kind, None
    except Exception as exc:
        return kind, f"启动干净浏览器失败：{type(exc).__name__}: {exc}"


def reset_clean_browser_profile() -> bool:
    """Delete all cookies, cache, and session data from the isolated AI browser profile."""
    profile = clean_browser_profile_dir()
    if not profile.exists():
        return True
    shutil.rmtree(profile, ignore_errors=True)
    return not profile.exists()

"""Startup local App & Capability Mirror for instant Windows app launching.

Scans installed Windows apps once in the background at Brain startup and caches
the index to `~/.freefall/app-catalog.json`:
  1. Built-in Windows tools & Store URIs (Calculator, Notepad, Settings, Paint, etc.)
  2. Windows Registry `App Paths` (HKLM + HKCU)
  3. Start Menu & Desktop `.lnk` shortcuts
  4. Windows 10/11 Store / UWP / MSIX apps via `Get-StartApps` (launched via `shell:AppsFolder\\<AppID>`)

This gives:
- < 1 ms in-memory lookup when executing `open "<name>"` (no repeated disk scans)
- Compact prompt injection telling GPT-6.1 Terra & GPT-Realtime-2.1 exactly which
  apps exist on this PC so they emit `open "计算器"` immediately instead of
  visually hunting through the Start Menu.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .fuzzy_match import cn_numerals_to_arabic, fuzzy_score, normalize_entity, phonetic_fold

CATALOG_FILE = "app-catalog.json"
CREATE_NO_WINDOW = 0x08000000

# Canonical Chinese <-> English synonym groups for fast, natural voice matching.
# NOTE: Generic "浏览器" / "browser" is resolved dynamically to the user's Windows
# default browser (via Registry UserChoice) rather than hardcoded to Edge or Chrome.
_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("计算器", "calculator", "calc", "微软计算器", "calculatorapp"),
    ("记事本", "notepad", "文本编辑器"),
    ("画图", "paint", "mspaint", "画板"),
    ("资源管理器", "文件资源管理器", "文件夹", "explorer", "此电脑"),
    ("任务管理器", "task manager", "taskmgr"),
    ("微软浏览器", "microsoft edge", "edge", "msedge"),
    ("谷歌浏览器", "谷歌", "chrome", "google chrome"),
    ("火狐", "火狐浏览器", "firefox"),
    ("brave", "brave browser", "brave浏览器"),
    ("设置", "系统设置", "windows 设置", "settings", "systemsettings"),
    ("照片", "相册", "photos", "图片查看器"),
    ("微软商店", "应用商店", "microsoft store", "store"),
    ("日历", "calendar", "outlookcal"),
    ("邮件", "邮箱", "mail", "outlook", "foxmail", "网易邮箱大师", "mailmaster", "thunderbird"),
    ("闹钟", "时钟", "clock", "alarms"),
    ("截图", "截图工具", "snipping tool", "screenclip"),
    ("终端", "windows terminal", "terminal", "powershell", "wt", "windowsterminal"),
    ("命令行", "cmd", "命令提示符"),
    ("微信", "wechat", "weixin"),
    ("企业微信", "企微", "wxwork"),
    ("qq", "腾讯qq"),
    ("钉钉", "dingtalk"),
    ("飞书", "feishu", "lark"),
    ("网易云音乐", "cloudmusic", "网易云"),
    ("qq音乐", "qqmusic"),
    ("word", "microsoft word", "winword", "wps文字"),
    ("excel", "microsoft excel", "wps表格"),
    ("ppt", "powerpoint", "microsoft powerpoint", "wps演示"),
    ("wps", "wps office"),
    ("vscode", "vs code", "visual studio code", "code"),
)

_SYNONYM_MAP: dict[str, tuple[str, ...]] = {}
for _group in _SYNONYM_GROUPS:
    for _term in _group:
        _SYNONYM_MAP[_term.lower()] = _group

BROWSER_GENERIC_TERMS = frozenset({"浏览器", "默认浏览器", "网页浏览器", "browser", "web browser", "default browser"})

# Windows ProgId prefix -> canonical browser display name & candidate executable stems.
_BROWSER_PROGID_MAP: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("msedge", "Microsoft Edge", ("msedge", "microsoft edge", "edge")),
    ("chrome", "Google Chrome", ("chrome", "google chrome")),
    ("firefox", "Firefox", ("firefox", "mozilla firefox", "火狐浏览器", "火狐")),
    ("brave", "Brave", ("brave", "brave browser")),
    ("opera", "Opera", ("opera", "opera browser")),
    ("vivaldi", "Vivaldi", ("vivaldi",)),
    ("arc", "Arc", ("arc",)),
    ("360se", "360安全浏览器", ("360se", "360安全浏览器", "360浏览器")),
    ("360chrome", "360极速浏览器", ("360chrome", "360极速浏览器")),
    ("qqbrowser", "QQ浏览器", ("qqbrowser", "qq浏览器")),
    ("sogouexplorer", "搜狗浏览器", ("sogouexplorer", "搜狗高速浏览器", "搜狗浏览器")),
    ("quark", "夸克浏览器", ("quark", "夸克")),
)

# App-List-First semantic categories: always check installed local apps in these
# categories BEFORE falling back to opening a web version in the default browser.
_CATEGORY_SPECS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "邮箱/邮件",
        ("邮箱", "邮件", "电子邮箱", "电子邮件", "mail", "email", "webmail", "网页邮箱", "网页邮件", "网页的邮件", "网页的邮箱"),
        ("outlook", "outlook (new)", "foxmail", "网易邮箱大师", "mailmaster", "thunderbird", "spark", "mailspring", "邮件", "mail", "hxmail", "olk"),
    ),
    (
        "音乐",
        ("音乐", "音乐软件", "音乐播放器", "听歌", "music"),
        ("网易云音乐", "cloudmusic", "qq音乐", "qqmusic", "酷狗音乐", "酷我音乐", "spotify", "apple music", "汽水音乐", "foobar2000"),
    ),
    (
        "视频播放器",
        ("视频播放器", "播放器"),
        ("potplayer", "vlc", "mpv", "哔哩哔哩", "bilibili", "爱奇艺", "腾讯视频", "优酷"),
    ),
    (
        "笔记",
        ("笔记", "笔记软件", "备忘录", "notes"),
        ("notion", "obsidian", "onenote", "印象笔记", "有道云笔记", "思源笔记", "便笺", "sticky notes"),
    ),
    (
        "网盘",
        ("网盘", "云盘"),
        ("百度网盘", "阿里云盘", "夸克网盘", "onedrive", "坚果云"),
    ),
)


def detect_windows_default_browser() -> tuple[str, tuple[str, ...]] | None:
    """Detect the user's configured default browser on Windows via Registry UserChoice.

    Returns ``(display_name, candidate_keys)`` or ``None`` if unavailable/non-Windows.
    """
    if sys.platform != "win32":
        return None
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:
        return None
    for proto in ("https", "http"):
        subkey = rf"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\{proto}\UserChoice"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                prog_id, _ = winreg.QueryValueEx(key, "ProgId")
                pid = str(prog_id or "").strip().lower()
                if not pid:
                    continue
                for prefix, display, cands in _BROWSER_PROGID_MAP:
                    if pid.startswith(prefix) or prefix in pid:
                        return display, cands
        except OSError:
            continue
    return None


@dataclass(frozen=True)
class AppEntry:
    name: str
    target: str
    kind: str  # "uri" | "exe" | "lnk" | "aumid"
    aliases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "target": self.target,
            "kind": self.kind,
            "aliases": list(self.aliases),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AppEntry | None:
        name = str(raw.get("name") or "").strip()
        target = str(raw.get("target") or "").strip()
        kind = str(raw.get("kind") or "").strip()
        if not name or not target or kind not in {"uri", "exe", "lnk", "aumid"}:
            return None
        aliases = tuple(str(a).strip() for a in (raw.get("aliases") or []) if str(a).strip())
        return cls(name=name, target=target, kind=kind, aliases=aliases)


def _norm(text: str) -> str:
    from .fuzzy_match import cn_numerals_to_arabic

    s = cn_numerals_to_arabic((text or "").strip()).lower()
    for suf in (".exe", ".lnk", ".app"):
        s = s.removesuffix(suf)
    return " ".join(s.split())


def _builtin_windows_entries() -> list[AppEntry]:
    """Always-available core Windows apps (work instantly even before disk scan finishes)."""
    entries: list[AppEntry] = [
        AppEntry("计算器", "calc.exe", "exe", ("calculator", "calc", "微软计算器")),
        AppEntry("记事本", "notepad.exe", "exe", ("notepad",)),
        AppEntry("画图", "mspaint.exe", "exe", ("paint", "mspaint")),
        AppEntry("资源管理器", "explorer.exe", "exe", ("文件资源管理器", "文件夹", "explorer")),
        AppEntry("任务管理器", "taskmgr.exe", "exe", ("task manager", "taskmgr")),
        AppEntry("设置", "ms-settings:", "uri", ("系统设置", "settings")),
        AppEntry("照片", "ms-photos:", "uri", ("相册", "photos")),
        AppEntry("微软商店", "ms-windows-store:", "uri", ("应用商店", "store", "microsoft store")),
        AppEntry("日历", "outlookcal:", "uri", ("calendar",)),
        AppEntry("闹钟", "ms-clock:", "uri", ("时钟", "clock")),
        AppEntry("截图工具", "ms-screenclip:", "uri", ("截图", "snipping tool")),
        AppEntry("终端", "wt.exe", "exe", ("windows terminal", "terminal", "powershell")),
        AppEntry("命令行", "cmd.exe", "exe", ("cmd", "命令提示符")),
    ]
    # Add installed browsers on standard Windows paths (without hardcoding generic "浏览器" to one).
    for display, exe_name, aliases, rels in (
        (
            "Microsoft Edge",
            "msedge.exe",
            ("edge", "微软浏览器", "msedge"),
            (Path("Microsoft") / "Edge" / "Application" / "msedge.exe",),
        ),
        (
            "Google Chrome",
            "chrome.exe",
            ("chrome", "谷歌浏览器", "谷歌"),
            (Path("Google") / "Chrome" / "Application" / "chrome.exe",),
        ),
        (
            "Firefox",
            "firefox.exe",
            ("firefox", "火狐", "火狐浏览器"),
            (Path("Mozilla Firefox") / "firefox.exe",),
        ),
    ):
        found = shutil.which(exe_name)
        if not found:
            for env_key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
                base = os.environ.get(env_key)
                if not base:
                    continue
                for rel in rels:
                    cand = Path(base) / rel
                    if cand.is_file():
                        found = str(cand)
                        break
                if found:
                    break
        if found:
            entries.append(AppEntry(display, found, "exe", aliases))
    return entries


def _scan_windows_registry_app_paths() -> list[AppEntry]:
    if sys.platform != "win32":
        return []
    out: list[AppEntry] = []
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:
        return out
    subkey_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey_path) as root:
                idx = 0
                while idx < 512:
                    try:
                        name = winreg.EnumKey(root, idx)
                    except OSError:
                        break
                    idx += 1
                    try:
                        with winreg.OpenKey(root, name) as app_key:
                            val, _ = winreg.QueryValueEx(app_key, "")
                            exe = str(val or "").strip().strip('"')
                            if exe and Path(exe).is_file():
                                stem = Path(name).stem
                                aliases = tuple(a for a in _SYNONYM_MAP.get(stem.lower(), ()) if a.lower() != stem.lower())
                                out.append(AppEntry(stem, exe, "exe", aliases))
                    except OSError:
                        continue
        except OSError:
            continue
    return out


_SKIP_EXE_STEMS = ("unins", "uninstall", "setup", "install", "update", "updater", "crash", "helper", "service", "daemon", "bugreport", "elevate")
_SUBDIR_EXE_HINTS = ("bin", "app", "client", "program", "release", "win64", "x64", "application")
_VERSION_SUFFIX_RE = re.compile(r"\s*(?:\(?\s*(?:64-?bit|32-?bit|x64|x86)\s*\)?|\bv?\d+(?:\.\d+){1,3}\b).*$", re.I)


def _extract_path_from_reg_cmd(raw: str) -> Path | None:
    s = (raw or "").strip()
    if not s:
        return None
    if s.startswith('"') and '"' in s[1:]:
        s = s[1 : s.index('"', 1)]
    else:
        if "," in s and not s.lower().endswith(".exe"):
            s = s.rsplit(",", 1)[0].strip()
        # Strip trailing CLI switches like " /S" or " --uninstall"
        m = re.match(r"^(.+?\.(?:exe|ico|dll|lnk))(?:\s|$)", s, re.I)
        if m:
            s = m.group(1)
    s = s.strip().strip('"')
    return Path(s) if s else None


def _extract_exe_from_uninstall(
    display_icon: str,
    install_loc: str,
    display_name: str,
    uninstall_str: str = "",
) -> str | None:
    """Resolve a launchable main .exe from Windows Uninstall registry metadata.

    Checks DisplayIcon (.exe), InstallLocation, DisplayIcon parent (even if .ico),
    UninstallString parent, and common depth-1 subdirs (bin/, app/, client/, etc.).
    """
    icon_path = _extract_path_from_reg_cmd(display_icon)
    if icon_path is not None and icon_path.suffix.lower() == ".exe":
        if icon_path.is_file() and not icon_path.stem.lower().startswith(_SKIP_EXE_STEMS):
            return str(icon_path)

    candidate_dirs: list[Path] = []
    loc = (install_loc or "").strip().strip('"')
    if loc:
        candidate_dirs.append(Path(loc))
    if icon_path is not None and icon_path.parent:
        candidate_dirs.append(icon_path.parent)
    uninst_path = _extract_path_from_reg_cmd(uninstall_str)
    if uninst_path is not None and uninst_path.parent:
        candidate_dirs.append(uninst_path.parent)

    seen_dirs: set[str] = set()
    exes: list[Path] = []
    for folder in candidate_dirs:
        key = str(folder).lower()
        if not key or key in seen_dirs or not folder.is_dir():
            continue
        seen_dirs.add(key)
        scan_dirs = [folder]
        try:
            for child in folder.iterdir():
                if child.is_dir() and child.name.lower() in _SUBDIR_EXE_HINTS:
                    scan_dirs.append(child)
        except OSError:
            pass
        for d in scan_dirs:
            try:
                for p in d.iterdir():
                    if (
                        p.is_file()
                        and p.suffix.lower() == ".exe"
                        and not p.stem.lower().startswith(_SKIP_EXE_STEMS)
                    ):
                        exes.append(p)
            except OSError:
                continue
    if exes:
        exes.sort(key=lambda p: (-fuzzy_score(display_name, p.stem), len(p.stem)))
        return str(exes[0])
    return None


def _scan_windows_uninstall_registry() -> list[AppEntry]:
    """Scan HKLM / WOW6432Node / HKCU Uninstall keys to discover ALL installed desktop apps
    (including apps installed on D:/E: drives or without Start Menu shortcuts, e.g. 网龙99U)."""
    if sys.platform != "win32":
        return []
    out: list[AppEntry] = []
    try:
        import winreg  # type: ignore[import-not-found]
    except Exception:
        return out
    locations = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    seen: set[str] = set()
    for hive, subkey in locations:
        try:
            with winreg.OpenKey(hive, subkey) as root:
                idx = 0
                while idx < 1024:
                    try:
                        key_name = winreg.EnumKey(root, idx)
                    except OSError:
                        break
                    idx += 1
                    try:
                        with winreg.OpenKey(root, key_name) as app_key:
                            try:
                                disp, _ = winreg.QueryValueEx(app_key, "DisplayName")
                            except OSError:
                                continue
                            name = str(disp or "").strip()
                            low = name.lower()
                            if (
                                not name
                                or len(name) > 80
                                or any(skip in low for skip in ("uninstall", "redistributable", "runtime", "sdk", "driver", "update for", "hotfix"))
                                or "卸载" in name
                            ):
                                continue
                            try:
                                sys_comp, _ = winreg.QueryValueEx(app_key, "SystemComponent")
                                if int(sys_comp or 0) == 1:
                                    continue
                            except OSError:
                                pass
                            nkey = _norm(name)
                            if not nkey or nkey in seen:
                                continue
                            try:
                                icon, _ = winreg.QueryValueEx(app_key, "DisplayIcon")
                            except OSError:
                                icon = ""
                            try:
                                loc, _ = winreg.QueryValueEx(app_key, "InstallLocation")
                            except OSError:
                                loc = ""
                            try:
                                uninst, _ = winreg.QueryValueEx(app_key, "UninstallString")
                            except OSError:
                                uninst = ""
                            exe = _extract_exe_from_uninstall(str(icon or ""), str(loc or ""), name, str(uninst or ""))
                            if not exe:
                                continue
                            seen.add(nkey)
                            stem = Path(exe).stem
                            extra_aliases = list(_SYNONYM_MAP.get(low, ()))
                            stripped_ver = _VERSION_SUFFIX_RE.sub("", name).strip()
                            if stripped_ver and stripped_ver != name and len(stripped_ver) >= 2:
                                extra_aliases.append(stripped_ver)
                            if stem and _norm(stem) != nkey:
                                extra_aliases.append(stem)
                            aliases = tuple(dict.fromkeys(a for a in extra_aliases if a and a.lower() != low))
                            out.append(AppEntry(name, exe, "exe", aliases))
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def _scan_windows_shortcuts() -> list[AppEntry]:
    if sys.platform != "win32":
        return []
    out: list[AppEntry] = []
    dirs = [
        Path(p) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        for p in (os.environ.get("APPDATA"), os.environ.get("ProgramData"))
        if p
    ]
    if os.environ.get("APPDATA"):
        dirs.insert(
            0,
            Path(os.environ["APPDATA"]) / "Microsoft" / "Internet Explorer" / "Quick Launch" / "User Pinned" / "TaskBar",
        )
    for env_key in ("USERPROFILE", "PUBLIC"):
        base = os.environ.get(env_key)
        if base:
            dirs.append(Path(base) / "Desktop")
    seen: set[str] = set()
    for root in dirs:
        if not root.is_dir():
            continue
        try:
            for lnk in root.rglob("*.lnk"):
                stem = lnk.stem.strip()
                key = stem.lower()
                if not stem or key in seen or "uninstall" in key or "卸载" in stem:
                    continue
                seen.add(key)
                aliases = tuple(a for a in _SYNONYM_MAP.get(key, ()) if a.lower() != key)
                out.append(AppEntry(stem, str(lnk), "lnk", aliases))
        except OSError:
            continue
    return out


def _scan_windows_start_apps() -> list[AppEntry]:
    """Index Windows 10/11 Store / UWP / MSIX apps via hidden PowerShell Get-StartApps."""
    if sys.platform != "win32":
        return []
    ps = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps:
        return []
    try:
        proc = subprocess.run(
            [
                ps,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        data = json.loads(proc.stdout)
        items = data if isinstance(data, list) else [data]
        out: list[AppEntry] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("Name") or "").strip()
            app_id = str(item.get("AppID") or "").strip()
            if not name or not app_id or "uninstall" in name.lower() or "卸载" in name:
                continue
            aliases = tuple(a for a in _SYNONYM_MAP.get(name.lower(), ()) if a.lower() != name.lower())
            out.append(AppEntry(name, app_id, "aumid", aliases))
        return out
    except Exception:
        return []


def scan_local_windows_apps() -> list[AppEntry]:
    """Collect a deduplicated mirror of ALL installed Windows apps
    (built-ins + Taskbar/Desktop/Start Menu shortcuts + Uninstall Registry + App Paths + Store)."""
    merged: dict[str, AppEntry] = {}
    for entry in (
        _builtin_windows_entries()
        + _scan_windows_shortcuts()
        + _scan_windows_uninstall_registry()
        + _scan_windows_registry_app_paths()
        + _scan_windows_start_apps()
    ):
        key = _norm(entry.name)
        if not key:
            continue
        if key not in merged:
            merged[key] = entry
        else:
            existing = merged[key]
            all_aliases = tuple(dict.fromkeys((*existing.aliases, *entry.aliases)))
            if existing.kind == "exe" and not Path(existing.target).is_absolute() and entry.kind in {"aumid", "lnk", "exe"}:
                merged[key] = AppEntry(existing.name, entry.target, entry.kind, all_aliases)
            else:
                merged[key] = AppEntry(existing.name, existing.target, existing.kind, all_aliases)
    return list(merged.values())


_OPEN_PREFIX_RE = re.compile(
    r"^(?:请|麻烦|帮我|给我|我要|我想|先|现在|立刻|马上|快|把|把我的)?\s*"
    r"(?:打开|启动|运行|开启|切到|切换到|调出|点开|进入|去|上|看看|找一下|打开一下|启动一下|"
    r"open|launch|start|run|switch\s+to|go\s+to)\s*(?:一下|下|这个|那个|我的|电脑里的|本地的|软件|应用)?\s*",
    re.I,
)
_OPEN_SUFFIX_RE = re.compile(
    r"\s*(?:这个软件|这个应用|软件|应用|客户端|程序|网页|网站|页面|吧|啊|呀|一下|看看|谢谢|了|呢)+$",
    re.I,
)


def extract_target_phrase(user_text: str) -> str:
    """Extract the target app/site phrase from a natural Chinese/English spoken command."""
    s = (user_text or "").strip().strip("，。！？,.!?\"'「」『』 ")
    if not s:
        return ""
    # If the user gave a multi-clause instruction like "打开网龙九十九游，然后点登录", focus on the first clause.
    first_clause = re.split(r"[，,。；;！!？?\n]|(?:然后|并且|再帮我|再把|并)", s, maxsplit=1)[0].strip()
    candidate = first_clause or s
    stripped = _OPEN_PREFIX_RE.sub("", candidate).strip()
    stripped = _OPEN_SUFFIX_RE.sub("", stripped).strip()
    return stripped or candidate


CATALOG_SCHEMA_VERSION = 3


class AppCatalog:
    """In-memory + disk-cached mirror of local Windows apps, capabilities, and recent changes."""

    def __init__(self, path: str | Path, *, entries: list[AppEntry] | None = None):
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        self._entries: list[AppEntry] = list(entries) if entries is not None else []
        self._refreshed_at: float = 0.0
        self._schema_version: int = CATALOG_SCHEMA_VERSION if entries is not None else 0
        self._refreshing: bool = False
        self._recent_changes: dict[str, Any] = {"added": [], "removed": [], "changed_at": 0.0}
        if entries is None:
            self._load_initial()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> AppCatalog:
        return cls(Path(data_dir).expanduser() / CATALOG_FILE)

    def _load_initial(self) -> None:
        loaded: list[AppEntry] = []
        recent_changes: dict[str, Any] = {"added": [], "removed": [], "changed_at": 0.0}
        schema_ver = 0
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                schema_ver = int(raw.get("version") or 0)
                for item in raw.get("apps", []):
                    if isinstance(item, dict):
                        ent = AppEntry.from_dict(item)
                        if ent is not None:
                            loaded.append(ent)
                self._refreshed_at = float(raw.get("updated_at") or 0.0)
                rc = raw.get("recent_changes")
                if isinstance(rc, dict):
                    recent_changes = {
                        "added": [str(x)[:80] for x in (rc.get("added") or [])[:20] if str(x).strip()],
                        "removed": [str(x)[:80] for x in (rc.get("removed") or [])[:20] if str(x).strip()],
                        "changed_at": float(rc.get("changed_at") or 0.0),
                    }
        except Exception:
            loaded = []
            schema_ver = 0
        if not loaded and sys.platform == "win32":
            loaded = _builtin_windows_entries()
        with self._lock:
            self._entries = loaded
            self._recent_changes = recent_changes
            self._schema_version = schema_ver

    def entries(self) -> list[AppEntry]:
        with self._lock:
            return list(self._entries)

    def refreshed_at(self) -> float:
        with self._lock:
            return self._refreshed_at

    def needs_schema_upgrade(self) -> bool:
        with self._lock:
            return self._schema_version < CATALOG_SCHEMA_VERSION

    def recent_changes(self) -> dict[str, Any]:
        with self._lock:
            return {
                "added": list(self._recent_changes.get("added") or []),
                "removed": list(self._recent_changes.get("removed") or []),
                "changed_at": float(self._recent_changes.get("changed_at") or 0.0),
            }

    def apply_scanned(self, scanned: list[AppEntry], *, save: bool = True) -> dict[str, Any]:
        """Update the catalog with a freshly scanned list and compute added/removed app diffs."""
        now = time.time()
        with self._lock:
            prev_by_key = {_norm(e.name): e.name for e in self._entries if _norm(e.name)}
            next_by_key = {_norm(e.name): e.name for e in scanned if _norm(e.name)}
            had_prior = bool(prev_by_key) and self._refreshed_at > 0.0
            added = sorted(next_by_key[k] for k in (next_by_key.keys() - prev_by_key.keys())) if had_prior else []
            removed = sorted(prev_by_key[k] for k in (prev_by_key.keys() - next_by_key.keys())) if had_prior else []
            self._entries = list(scanned)
            self._refreshed_at = now
            self._schema_version = CATALOG_SCHEMA_VERSION
            if added or removed:
                self._recent_changes = {
                    "added": added[:20],
                    "removed": removed[:20],
                    "changed_at": round(now, 1),
                }
            rc_copy = {
                "added": list(self._recent_changes.get("added") or []),
                "removed": list(self._recent_changes.get("removed") or []),
                "changed_at": float(self._recent_changes.get("changed_at") or 0.0),
            }
        if save:
            self._save(scanned, rc_copy)
        return {"added": added[:20], "removed": removed[:20], "total": len(scanned)}

    def refresh_sync(self) -> list[AppEntry]:
        scanned = scan_local_windows_apps() if sys.platform == "win32" else []
        if scanned:
            self.apply_scanned(scanned, save=True)
        return self.entries()

    def refresh_async(self, *, min_interval_s: float = 120.0) -> None:
        if sys.platform != "win32":
            return
        with self._lock:
            needs_upgrade = self._schema_version < CATALOG_SCHEMA_VERSION
            if self._refreshing:
                return
            if not needs_upgrade and self._refreshed_at and time.time() - self._refreshed_at < min_interval_s:
                return
            self._refreshing = True

        def _worker() -> None:
            try:
                self.refresh_sync()
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_worker, name="voxpilot-app-catalog", daemon=True).start()

    def _save(self, entries: list[AppEntry], recent_changes: dict[str, Any] | None = None) -> None:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
            rc = recent_changes if recent_changes is not None else self.recent_changes()
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(
                        {
                            "version": CATALOG_SCHEMA_VERSION,
                            "updated_at": round(time.time(), 1),
                            "recent_changes": rc,
                            "apps": [e.to_dict() for e in entries],
                        },
                        fh,
                        ensure_ascii=False,
                        indent=2,
                    )
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except Exception:
            pass

    def default_browser_entry(self, *, detector=None) -> AppEntry | None:
        """Return the SINGLE installed AppEntry matching the user's Windows default browser.

        Never opens two browsers. Falls back to the first installed browser in deterministic
        order (Edge -> Chrome -> Firefox -> any known browser) only when UserChoice is absent.
        """
        items = self.entries()
        if not items:
            return None
        detect_fn = detector if detector is not None else detect_windows_default_browser
        detected = detect_fn()
        if detected is not None:
            _disp, cands = detected
            cand_set = {_norm(c) for c in cands}
            for ent in items:
                keys = {_norm(ent.name), *(_norm(a) for a in ent.aliases)}
                if cand_set & keys or any(c in k for c in cand_set for k in keys if c):
                    return ent
        # Fallback priority when OS default browser registry key is absent: Edge first on Windows, then Chrome/Firefox.
        for _prefix, _display, cands in _BROWSER_PROGID_MAP:
            cand_set = {_norm(c) for c in cands}
            for ent in items:
                keys = {_norm(ent.name), *(_norm(a) for a in ent.aliases)}
                if cand_set & keys:
                    return ent
        return None

    def resolve_category(self, query: str) -> tuple[str, AppEntry | None] | None:
        """If `query` names an app category (e.g. '邮箱'/'邮件'/'音乐'/'笔记'), search local
        installed apps FIRST and return ``(category_label, matched_entry_or_None)``.
        Returns ``None`` if `query` is not a category query.
        """
        q = _norm(query)
        if not q:
            return None
        items = self.entries()
        for label, triggers, candidates in _CATEGORY_SPECS:
            if any(q == _norm(t) or _norm(t) in q for t in triggers):
                cand_norm = [_norm(c) for c in candidates]
                # Prefer exact candidate match first in priority order.
                for cand in cand_norm:
                    for ent in items:
                        keys = {_norm(ent.name), *(_norm(a) for a in ent.aliases)}
                        if cand in keys:
                            return label, ent
                for cand in cand_norm:
                    for ent in items:
                        keys = [_norm(ent.name), *(_norm(a) for a in ent.aliases)]
                        if any(cand in k for k in keys):
                            return label, ent
                return label, None
        return None

    def resolve(self, query: str, *, habit_store: Any = None) -> AppEntry | None:
        q = _norm(query)
        if not q:
            return None
        items = self.entries()

        # 0. System 2 Habit Memory instant alias recall (e.g. "网龙九十九游" -> "网龙99U").
        if habit_store is not None:
            try:
                aliased = habit_store.lookup_app_alias(query)
                if aliased:
                    an = _norm(aliased)
                    for ent in items:
                        if _norm(ent.name) == an:
                            return ent
            except Exception:
                pass

        # 1. Generic browser request -> ALWAYS resolve strictly to the user's single default browser!
        if q in BROWSER_GENERIC_TERMS:
            return self.default_browser_entry()
        terms = {q}
        if q in _SYNONYM_MAP:
            terms.update(_norm(t) for t in _SYNONYM_MAP[q])

        # 2. Exact match on display name or alias (with Chinese->Arabic numeral normalization).
        for ent in items:
            keys = {_norm(ent.name), *(_norm(a) for a in ent.aliases)}
            if terms & keys:
                return ent
        # 2b. Exact phonetic-folded match (e.g. "网龙99游" / "网龙九十九游" == "网龙99u").
        qf = phonetic_fold(query)
        if qf:
            for ent in items:
                fkeys = {phonetic_fold(ent.name), *(phonetic_fold(a) for a in ent.aliases)}
                if qf in fkeys:
                    return ent
        # 3. App-List-First semantic category match (e.g. '邮箱' -> Outlook / Foxmail / 网易邮箱大师).
        cat = self.resolve_category(q)
        if cat is not None and cat[1] is not None:
            return cat[1]
        # 4. Prefix or substring match (prefer habit-familiar & shortest display name).
        substring_hits: list[tuple[int, int, AppEntry]] = []
        for ent in items:
            keys = [_norm(ent.name), *(_norm(a) for a in ent.aliases)]
            for k in keys:
                if any(t and len(t) >= 2 and len(k) >= 2 and (t in k or k in t) for t in terms):
                    uses = 0
                    if habit_store is not None:
                        try:
                            uses = int(habit_store.app_use_count(ent.name) or 0)
                        except Exception:
                            uses = 0
                    substring_hits.append((-uses, len(ent.name), ent))
                    break
        if substring_hits:
            substring_hits.sort(key=lambda triple: (triple[0], triple[1]))
            return substring_hits[0][2]

        # 5. Chinese-aware numeral + phonetic fuzzy match across ALL installed apps.
        nq = normalize_entity(query)
        if len(nq) >= 2:
            best_fuzzy: tuple[float, float, int, AppEntry] | None = None
            for ent in items:
                raw_score = max(
                    (fuzzy_score(query, cand) for cand in (ent.name, *ent.aliases) if cand),
                    default=0.0,
                )
                if raw_score < 0.72:
                    continue
                boost = 0.0
                if habit_store is not None:
                    try:
                        uses = int(habit_store.app_use_count(ent.name) or 0)
                        boost = min(0.06, 0.015 * uses)
                    except Exception:
                        boost = 0.0
                total_score = raw_score + boost
                cand_tuple = (total_score, raw_score, -len(ent.name), ent)
                if best_fuzzy is None or cand_tuple[:3] > best_fuzzy[:3]:
                    best_fuzzy = cand_tuple
            if best_fuzzy is not None:
                return best_fuzzy[3]

        # 6. Direct executable on PATH (safe bare names only).
        if all(ch.isalnum() or ch in "._-" for ch in query.strip()):
            resolved = shutil.which(query.strip()) or shutil.which(query.strip() + ".exe")
            if resolved:
                return AppEntry(Path(resolved).stem, resolved, "exe")
        return None

    def request_resolution_hint(
        self,
        user_text: str,
        *,
        habit_store: Any = None,
        bookmark_index: Any = None,
    ) -> str | None:
        """Build a 3-tier routing hint: Tier-0 Habit Memory -> Tier-1 Local Apps (fuzzy) -> Tier-2 Bookmarks."""
        text = (user_text or "").strip()
        if not text:
            return None
        low = text.lower()
        phrase = extract_target_phrase(text)
        def_browser = self.default_browser_entry()
        browser_name = def_browser.name if def_browser is not None else "Microsoft Edge"

        # Tier 0: System 2 Habit Memory instant recall (remembered frequently used apps & spoken aliases).
        if habit_store is not None:
            try:
                recalled = habit_store.recall_target(phrase) or habit_store.recall_target(text)
            except Exception:
                recalled = None
            if recalled is not None and recalled.kind == "app":
                matched_ent = self.resolve(recalled.name, habit_store=None)
                if matched_ent is not None:
                    alias_note = f" (spoken alias matched {phrase!r})" if phrase and _norm(phrase) != _norm(matched_ent.name) else ""
                    tactic_note = f" Typical usage: {', '.join(recalled.common_actions[:2])}." if recalled.common_actions else ""
                    return (
                        f"USER HABIT MEMORY (INSTANT RECALL): The user frequently uses local app {matched_ent.name!r} "
                        f"(used {recalled.use_count}x{alias_note}). Launch it IMMEDIATELY via open \"{matched_ent.name}\" — "
                        f"DO NOT hunt or search the web.{tactic_note}"
                    )

        # Tier 1a: Generic browser request -> single Windows default browser.
        if any(term in low for term in ("浏览器", "browser")) and not any(
            spec in low for spec in ("chrome", "谷歌", "firefox", "火狐", "edge", "brave")
        ):
            return (
                f"APP-LIST-FIRST RULE (Browser): The user's single default browser is {browser_name!r}. "
                f'Use open "{browser_name}" ONCE. NEVER launch Google Chrome and Microsoft Edge together or open a second browser.'
            )

        # Tier 1b: Semantic category (邮箱/音乐/笔记/网盘) -> check local installed apps FIRST.
        cat = self.resolve_category(text)
        if cat is not None:
            label, matched = cat
            if matched is not None:
                return (
                    f"APP-LIST-FIRST RULE ({label}): Checked the user's installed App List and found local app "
                    f'{matched.name!r}. Prefer launching local app first via open "{matched.name}" before falling back to a web browser.'
                )
            return (
                f"APP-LIST-FIRST RULE ({label}): Checked the user's installed App List — NO local {label} app is installed. "
                f'Fall back to the web version using ONLY the single default browser via open "{browser_name}" (NEVER launch two browsers).'
            )

        # Tier 1c: Exact normalized substring match against EVERY installed local app.
        norm_text = _norm(text)
        best_match: tuple[int, AppEntry] | None = None
        for ent in self.entries():
            if _norm(ent.name) in BROWSER_GENERIC_TERMS:
                continue
            for k in (ent.name, *ent.aliases):
                nk = _norm(k)
                if len(nk) < 2 or nk in {"app", "exe", "web", "设置", "文件"}:
                    continue
                if nk in norm_text and (best_match is None or len(nk) > best_match[0]):
                    best_match = (len(nk), ent)
        if best_match is not None:
            ent = best_match[1]
            return (
                f"APP-LIST-FIRST MATCH: Local app {ent.name!r} IS installed in the user's App List. "
                f'Launch it directly via open "{ent.name}" FIRST — DO NOT search for it in a web browser.'
            )

        # Tier 1d: Chinese numeral + phonetic fuzzy match on the extracted phrase (e.g. "网龙九十九游" -> "网龙99U").
        if phrase and len(normalize_entity(phrase)) >= 2 and _norm(phrase) not in BROWSER_GENERIC_TERMS:
            fuzzy_ent = self.resolve(phrase, habit_store=habit_store)
            if fuzzy_ent is not None and _norm(fuzzy_ent.name) not in BROWSER_GENERIC_TERMS:
                return (
                    f"APP-LIST-FIRST FUZZY MATCH: Local app {fuzzy_ent.name!r} IS installed on this PC "
                    f"(fuzzy-matched spoken phrase {phrase!r}). Launch it directly via open \"{fuzzy_ent.name}\" FIRST — "
                    "DO NOT search for it in a web browser."
                )

        # Tier 0 (Site): Habit Memory remembered frequent website (only after confirming NO local app matched).
        if habit_store is not None:
            try:
                recalled_site = habit_store.recall_target(phrase, kind="site") or habit_store.recall_target(text, kind="site")
            except Exception:
                recalled_site = None
            if recalled_site is not None and recalled_site.target:
                return (
                    f"USER HABIT MEMORY (FREQUENT SITE): No local desktop app matched {phrase!r}, "
                    f"but the user frequently visits {recalled_site.name!r} ({recalled_site.target}, used {recalled_site.use_count}x). "
                    f'Open the single default browser via open "{browser_name}" and navigate to {recalled_site.target}.'
                )

        # Tier 2: Browser Bookmarks on-demand fallback (ONLY when no local app matched; top 1-3 hits only).
        if bookmark_index is not None and phrase and len(normalize_entity(phrase)) >= 2:
            try:
                bm_hits = bookmark_index.search(phrase, limit=3, min_score=0.72)
            except Exception:
                bm_hits = []
            if bm_hits:
                lines = [f"  - {bm.title}: {bm.url}" for bm, _score in bm_hits]
                return (
                    f"BOOKMARK FALLBACK (TIER-2): No local desktop app matched {phrase!r}. "
                    f"Found matching local browser bookmark(s):\n" + "\n".join(lines) + "\n"
                    f'Open ONLY the single default browser via open "{browser_name}" and navigate directly to the best matching URL.'
                )
        return None

    def launch_resolved(self, query: str, *, habit_store: Any = None) -> tuple[str | None, AppEntry | None]:
        """Launch an app from the cached mirror and return ``(error_or_None, resolved_AppEntry)``."""
        entry = self.resolve(query, habit_store=habit_store)
        if entry is None:
            return f"open_not_found: {query}", None
        try:
            if entry.kind in {"uri", "lnk"}:
                os.startfile(entry.target)  # type: ignore[attr-defined]
                return None, entry
            if entry.kind == "aumid":
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{entry.target}"])
                return None, entry
            if entry.kind == "exe":
                resolved = entry.target if Path(entry.target).is_file() else (shutil.which(entry.target) or entry.target)
                exe_path = Path(resolved)
                cwd = str(exe_path.parent) if exe_path.is_file() else None
                try:
                    subprocess.Popen([resolved], cwd=cwd)
                except OSError:
                    # Fallback (e.g. WinError 740 elevation or shell-registered exe): let ShellExecuteW launch cleanly.
                    if hasattr(os, "startfile"):
                        os.startfile(resolved)  # type: ignore[attr-defined]
                    else:
                        raise
                return None, entry
        except Exception as exc:
            # Fallback: for calc.exe on locked-down Windows 11, try calculator: URI.
            if _norm(query) in {"计算器", "calculator", "calc"}:
                try:
                    os.startfile("calculator:")  # type: ignore[attr-defined]
                    return None, entry
                except Exception:
                    pass
            return f"open_failed: {type(exc).__name__}: {exc}", entry
        return f"open_not_found: {query}", entry

    def launch(self, query: str, *, habit_store: Any = None) -> str | None:
        """Launch an app from the cached mirror in < 1 ms lookup time. Returns None on success."""
        err, _entry = self.launch_resolved(query, habit_store=habit_store)
        return err

    def prompt_summary(self, max_apps: int = 90) -> str:
        """Compact capability + installed-app mirror string for model prompts."""
        items = self.entries()
        if not items:
            return ""
        kind_rank = {"lnk": 0, "exe": 1, "aumid": 2, "uri": 3}
        ordered = sorted(items, key=lambda e: (kind_rank.get(e.kind, 4), e.name.lower()))
        names: list[str] = []
        seen: set[str] = set()
        for ent in ordered:
            label = ent.name
            if ent.aliases:
                en = next((a for a in ent.aliases if a.isascii() and a.lower() != ent.name.lower()), None)
                if en and not ent.name.isascii():
                    label = f"{ent.name}({en})"
            key = label.lower()
            if key in seen:
                continue
            seen.add(key)
            names.append(label)
            if len(names) >= max_apps:
                break
        def_browser = self.default_browser_entry()
        browser_line = (
            f"- Default browser: {def_browser.name} (ALWAYS use this single browser for generic '浏览器'/'browser' or web fallback; NEVER launch two browsers)\n"
            if def_browser is not None
            else ""
        )
        return (
            "Local Windows App & Capability Mirror (APP-LIST-FIRST POLICY: whenever the user asks for an app or "
            "service like 邮箱/邮件/音乐/笔记/微信, ALWAYS check this Installed Apps list FIRST and launch the matching "
            "local app via open \"AppName\"; ONLY open the single Default Browser for a web version if no matching "
            "local app is installed. Never click Start Menu or taskbar to hunt for apps unless open fails):\n"
            f"{browser_line}"
            f"- Installed apps ({len(items)} indexed): {', '.join(names)}"
        )


_GLOBAL_CATALOGS: dict[str, AppCatalog] = {}
_CATALOG_LOCK = threading.Lock()


def get_app_catalog(data_dir: str | Path | None = None) -> AppCatalog:
    base = Path(data_dir or (Path.home() / ".freefall")).expanduser().resolve()
    key = str(base).lower()
    with _CATALOG_LOCK:
        cat = _GLOBAL_CATALOGS.get(key)
        if cat is None:
            cat = AppCatalog.in_data_dir(base)
            cat.refresh_async()
            _GLOBAL_CATALOGS[key] = cat
        return cat

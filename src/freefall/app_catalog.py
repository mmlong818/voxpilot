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
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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
    s = (text or "").strip().lower()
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


def _scan_windows_shortcuts() -> list[AppEntry]:
    if sys.platform != "win32":
        return []
    out: list[AppEntry] = []
    dirs = [
        Path(p) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        for p in (os.environ.get("APPDATA"), os.environ.get("ProgramData"))
        if p
    ]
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
    """Collect a deduplicated mirror of installed Windows apps (built-ins + Registry + Shortcuts + Store)."""
    merged: dict[str, AppEntry] = {}
    for entry in (
        _builtin_windows_entries()
        + _scan_windows_registry_app_paths()
        + _scan_windows_shortcuts()
        + _scan_windows_start_apps()
    ):
        key = _norm(entry.name)
        if not key:
            continue
        if key not in merged:
            merged[key] = entry
        else:
            # Prefer StartApps AUMID or explicit full exe path over bare exe name for Store apps.
            existing = merged[key]
            all_aliases = tuple(dict.fromkeys((*existing.aliases, *entry.aliases)))
            if existing.kind == "exe" and not Path(existing.target).is_absolute() and entry.kind in {"aumid", "lnk"}:
                merged[key] = AppEntry(existing.name, entry.target, entry.kind, all_aliases)
            else:
                merged[key] = AppEntry(existing.name, existing.target, existing.kind, all_aliases)
    return list(merged.values())


class AppCatalog:
    """In-memory + disk-cached mirror of local Windows apps and capabilities."""

    def __init__(self, path: str | Path, *, entries: list[AppEntry] | None = None):
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        self._entries: list[AppEntry] = list(entries) if entries is not None else []
        self._refreshed_at: float = 0.0
        self._refreshing: bool = False
        if entries is None:
            self._load_initial()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> AppCatalog:
        return cls(Path(data_dir).expanduser() / CATALOG_FILE)

    def _load_initial(self) -> None:
        loaded: list[AppEntry] = []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            for item in raw.get("apps", []) if isinstance(raw, dict) else []:
                if isinstance(item, dict):
                    ent = AppEntry.from_dict(item)
                    if ent is not None:
                        loaded.append(ent)
            self._refreshed_at = float(raw.get("updated_at") or 0.0) if isinstance(raw, dict) else 0.0
        except Exception:
            loaded = []
        if not loaded and sys.platform == "win32":
            loaded = _builtin_windows_entries()
        with self._lock:
            self._entries = loaded

    def entries(self) -> list[AppEntry]:
        with self._lock:
            return list(self._entries)

    def refresh_sync(self) -> list[AppEntry]:
        scanned = scan_local_windows_apps() if sys.platform == "win32" else []
        if scanned:
            with self._lock:
                self._entries = scanned
                self._refreshed_at = time.time()
            self._save(scanned)
        return self.entries()

    def refresh_async(self, *, min_interval_s: float = 120.0) -> None:
        if sys.platform != "win32":
            return
        with self._lock:
            if self._refreshing or (self._refreshed_at and time.time() - self._refreshed_at < min_interval_s):
                return
            self._refreshing = True

        def _worker() -> None:
            try:
                self.refresh_sync()
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_worker, name="voxpilot-app-catalog", daemon=True).start()

    def _save(self, entries: list[AppEntry]) -> None:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(
                        {
                            "version": 1,
                            "updated_at": round(time.time(), 1),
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

    def resolve(self, query: str) -> AppEntry | None:
        q = _norm(query)
        if not q:
            return None
        # Generic browser request -> ALWAYS resolve strictly to the user's single default browser!
        if q in BROWSER_GENERIC_TERMS:
            return self.default_browser_entry()
        terms = {q}
        if q in _SYNONYM_MAP:
            terms.update(_norm(t) for t in _SYNONYM_MAP[q])

        items = self.entries()
        # 1. Exact match on display name or alias.
        for ent in items:
            keys = {_norm(ent.name), *(_norm(a) for a in ent.aliases)}
            if terms & keys:
                return ent
        # 2. App-List-First semantic category match (e.g. '邮箱' -> Outlook / Foxmail / 网易邮箱大师).
        cat = self.resolve_category(q)
        if cat is not None and cat[1] is not None:
            return cat[1]
        # 3. Prefix or substring match (prefer shortest display name to avoid wrong helper tools).
        substring_hits: list[tuple[int, AppEntry]] = []
        for ent in items:
            keys = [_norm(ent.name), *(_norm(a) for a in ent.aliases)]
            for k in keys:
                if any(t and (t in k or k in t) for t in terms):
                    substring_hits.append((len(ent.name), ent))
                    break
        if substring_hits:
            substring_hits.sort(key=lambda pair: pair[0])
            return substring_hits[0][1]
        # 4. Direct executable on PATH (safe bare names only).
        if all(ch.isalnum() or ch in "._-" for ch in query.strip()):
            resolved = shutil.which(query.strip()) or shutil.which(query.strip() + ".exe")
            if resolved:
                return AppEntry(Path(resolved).stem, resolved, "exe")
        return None

    def request_resolution_hint(self, user_text: str) -> str | None:
        """Build an explicit App-List-First routing hint for the planner/live model based on user_text."""
        text = (user_text or "").strip()
        if not text:
            return None
        low = text.lower()
        def_browser = self.default_browser_entry()
        browser_name = def_browser.name if def_browser is not None else "Microsoft Edge"
        if any(term in low for term in ("浏览器", "browser")) and not any(
            spec in low for spec in ("chrome", "谷歌", "firefox", "火狐", "edge", "brave")
        ):
            return (
                f"APP-LIST-FIRST RULE (Browser): The user's single default browser is {browser_name!r}. "
                f'Use open "{browser_name}" ONCE. NEVER launch Google Chrome and Microsoft Edge together or open a second browser.'
            )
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
        # Check EVERY installed app in the user's App List against user_text so local apps
        # ALWAYS take priority over searching the web!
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
        return None

    def launch(self, query: str) -> str | None:
        """Launch an app from the cached mirror in < 1 ms lookup time. Returns None on success."""
        entry = self.resolve(query)
        if entry is None:
            return f"open_not_found: {query}"
        try:
            if entry.kind in {"uri", "lnk"}:
                os.startfile(entry.target)  # type: ignore[attr-defined]
                return None
            if entry.kind == "aumid":
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{entry.target}"])
                return None
            if entry.kind == "exe":
                resolved = entry.target if Path(entry.target).is_file() else (shutil.which(entry.target) or entry.target)
                subprocess.Popen([resolved])
                return None
        except Exception as exc:
            # Fallback: for calc.exe on locked-down Windows 11, try calculator: URI.
            if _norm(query) in {"计算器", "calculator", "calc"}:
                try:
                    os.startfile("calculator:")  # type: ignore[attr-defined]
                    return None
                except Exception:
                    pass
            return f"open_failed: {type(exc).__name__}: {exc}"
        return f"open_not_found: {query}"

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


_GLOBAL_CATALOG: AppCatalog | None = None


def get_app_catalog(data_dir: str | Path | None = None) -> AppCatalog:
    global _GLOBAL_CATALOG
    if _GLOBAL_CATALOG is None:
        base = data_dir or (Path.home() / ".freefall")
        _GLOBAL_CATALOG = AppCatalog.in_data_dir(base)
        _GLOBAL_CATALOG.refresh_async()
    return _GLOBAL_CATALOG

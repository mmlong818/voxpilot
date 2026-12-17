"""Persistent Computer Environment Atlas & Per-App Trial-and-Error Memory for VoxPilot.

Two complementary long-term memory layers stored locally in `<data_dir>`:

1. **Computer Environment Atlas (`env-atlas.json`)**
   - Scans drives/volumes and key user directories (Desktop, Documents, Downloads,
     Pictures, Videos, Music, OneDrive, plus bounded top-level folders of data drives)
     on first launch, persists to disk for <2ms startup load, and refreshes
     automatically when stale (6h) or on demand — strictly skipping sensitive/system
     folders (`.ssh`, `.git`, `AppData`, `node_modules`, `$RECYCLE.BIN`, etc.) and
     NEVER reading file contents.

2. **Per-App Skill & Experience Memory (`app-memory.json`)**
   - Every app VoxPilot encounters builds an evolving skill profile:
     - `controls`: discovered UI controls/menus/buttons harvested from UIA scans
       (strictly excluding password fields and sensitive labels).
     - `working_tactics`: verified actions/shortcuts/controls that produced real
       screen progress, reinforced on repeat success.
     - `pitfalls`: failed attempts, rejected actions, or stale-screen clicks so
       VoxPilot avoids repeating past mistakes (with self-healing demotion when an
       app updates its UI and a previously working tactic starts failing).
     - `episodes`: compact goal -> outcome -> worked/avoid summaries from every
       completed or failed attempt.
   - Typed text literals are always redacted to `<text>` so user messages, secrets,
     and passwords are NEVER written to memory files.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .app_notes import app_key

ATLAS_FILE = "env-atlas.json"
APP_MEMORY_FILE = "app-memory.json"

ATLAS_STALE_S = 6 * 3600.0
MAX_FOLDERS = 160
MAX_APPS_MEMORY = 80
MAX_CONTROLS_PER_APP = 32
MAX_TACTICS_PER_APP = 24
MAX_PITFALLS_PER_APP = 20
MAX_EPISODES_PER_APP = 10

_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".ssh",
        ".gnupg",
        ".aws",
        ".azure",
        ".kube",
        ".npm",
        ".cache",
        ".cargo",
        ".rustup",
        ".venv",
        "venv",
        "__pycache__",
        "node_modules",
        "appdata",
        "programdata",
        "windows",
        "program files",
        "program files (x86)",
        "$recycle.bin",
        "system volume information",
        "recovery",
        "perflogs",
        "msocache",
        "intel",
        "amd",
        "nvidia",
        "windowsapps",
        "library",
        "tmp",
        "temp",
    }
)

_SENSITIVE_LABEL_RE = re.compile(
    r"(?:password|passwd|passcode|pin\s*code|secret|api[_\s-]?key|token|cvv|credit\s*card|"
    r"密码|口令|密钥|银行卡|支付密码|验证码|身份证)",
    re.I,
)

_TYPE_CMD_RE = re.compile(r'^(type|el_type)\s+(.+)$', re.I)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _clean_text(text: str, limit: int = 120) -> str:
    s = _CTRL_CHARS_RE.sub(" ", str(text or "")).strip()
    s = " ".join(s.split())
    return s[:limit]


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        for delay in (0.002, 0.008, 0.025, 0.06):
            try:
                os.replace(tmp, path)
                return
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32):
                    raise
                time.sleep(delay)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _region_label(x: float, y: float, w: float, h: float, fw: int, fh: int) -> str:
    if fw <= 0 or fh <= 0:
        return ""
    cx = (x + w * 0.5) / fw
    cy = (y + h * 0.5) / fh
    vert = "top" if cy < 0.33 else ("bottom" if cy > 0.67 else "mid")
    horiz = "left" if cx < 0.33 else ("right" if cx > 0.67 else "center")
    if vert == "mid" and horiz == "center":
        return "center"
    return f"{vert}-{horiz}"


def sanitize_action_for_memory(raw_line: str) -> str:
    """Strip literal user text from `type` commands so private text/secrets are never persisted."""
    line = _clean_text(raw_line, 180)
    if not line:
        return ""
    # Strip trailing status suffixes like " (confirmed by user)"
    if " (" in line and line.endswith(")"):
        line = line.rsplit(" (", 1)[0].strip()
    low = line.lower()
    if low.startswith("say ") or low.startswith("done"):
        return ""
    if re.match(r"^(?:type|set_value)\s+#\d+\s+", low):
        head = line.split(None, 2)[:2]
        return f"{head[0]} {head[1]} <text>"
    if low.startswith("type "):
        return "type <text>"
    if low.startswith("type_into "):
        parts = line.split(None, 3)
        if len(parts) >= 3:
            return f"type_into {parts[1]} {parts[2]} <text>"
        return "type_into <text>"
    m = _TYPE_CMD_RE.match(line)
    if m:
        return f"{m.group(1).lower()} <text>"
    return line


def _is_sensitive_label(text: str) -> bool:
    return bool(_SENSITIVE_LABEL_RE.search(text or ""))


# ---------------------------------------------------------------------------
# Layer 1: Persistent Computer Environment Atlas (Drives + Directories)
# ---------------------------------------------------------------------------


@dataclass
class DriveEntry:
    root: str
    label: str = ""
    free_gb: float = 0.0
    total_gb: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DriveEntry | None:
        root = _clean_text(raw.get("root") or "", 64)
        if not root:
            return None
        return cls(
            root=root,
            label=_clean_text(raw.get("label") or "", 64),
            free_gb=round(float(raw.get("free_gb") or 0.0), 1),
            total_gb=round(float(raw.get("total_gb") or 0.0), 1),
        )


@dataclass
class FolderEntry:
    path: str
    name: str
    category: str = ""  # desktop | documents | downloads | pictures | videos | music | onedrive | drive
    depth: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FolderEntry | None:
        p = _clean_text(raw.get("path") or "", 260)
        name = _clean_text(raw.get("name") or "", 100)
        if not p or not name:
            return None
        return cls(
            path=p,
            name=name,
            category=_clean_text(raw.get("category") or "", 32),
            depth=int(raw.get("depth") or 0),
        )


def _should_skip_dir(name: str) -> bool:
    low = (name or "").strip().lower()
    if not low or low.startswith(".") or low.startswith("$"):
        return True
    if low in _SKIP_DIR_NAMES:
        return True
    if _is_sensitive_label(low):
        return True
    return False


def _windows_volume_label(root: str) -> str:
    if sys.platform != "win32":
        return ""
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(128)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
            ctypes.c_wchar_p(root),
            buf,
            len(buf),
            None,
            None,
            None,
            None,
            0,
        )
        return _clean_text(buf.value, 48) if ok else ""
    except Exception:
        return ""


def scan_local_drives() -> list[DriveEntry]:
    drives: list[DriveEntry] = []
    if sys.platform == "win32":
        try:
            import ctypes

            mask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
        except Exception:
            mask = 0
        for idx in range(26):
            if not (mask & (1 << idx)):
                continue
            letter = chr(ord("A") + idx)
            root = f"{letter}:\\"
            try:
                usage = shutil.disk_usage(root)
                drives.append(
                    DriveEntry(
                        root=root,
                        label=_windows_volume_label(root),
                        free_gb=round(usage.free / (1024**3), 1),
                        total_gb=round(usage.total / (1024**3), 1),
                    )
                )
            except OSError:
                continue
        return drives

    # POSIX (macOS / Linux)
    try:
        usage = shutil.disk_usage(str(Path.home()))
        drives.append(
            DriveEntry(
                root="/",
                label="System",
                free_gb=round(usage.free / (1024**3), 1),
                total_gb=round(usage.total / (1024**3), 1),
            )
        )
    except OSError:
        pass
    return drives


def scan_local_folders(
    *,
    home_dir: Path | None = None,
    drives: list[DriveEntry] | None = None,
    max_folders: int = MAX_FOLDERS,
    time_budget_s: float = 0.55,
) -> list[FolderEntry]:
    """Scan key user directories (depth 1-2) and top-level folders of data drives.

    Strictly skips hidden/system/sensitive directories and NEVER inspects file contents.
    """
    home = (home_dir or Path.home()).expanduser()
    deadline = time.monotonic() + max(0.05, time_budget_s)
    out: list[FolderEntry] = []
    seen: set[str] = set()

    def _add(p: Path, category: str, depth: int, display: str | None = None) -> bool:
        if len(out) >= max_folders or time.monotonic() > deadline:
            return False
        key = str(p).lower()
        if key in seen:
            return True
        seen.add(key)
        out.append(
            FolderEntry(
                path=str(p),
                name=_clean_text(display or p.name or str(p), 80),
                category=category,
                depth=depth,
            )
        )
        return len(out) < max_folders

    def _walk_children(parent: Path, category: str, depth: int, max_depth: int, per_dir_cap: int = 24) -> None:
        if depth > max_depth or len(out) >= max_folders or time.monotonic() > deadline:
            return
        try:
            entries = sorted(os.scandir(parent), key=lambda e: e.name.lower())
        except OSError:
            return
        count = 0
        for entry in entries:
            if count >= per_dir_cap or len(out) >= max_folders or time.monotonic() > deadline:
                break
            try:
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if _should_skip_dir(entry.name):
                continue
            child = Path(entry.path)
            if not _add(child, category, depth):
                break
            count += 1
            if depth < max_depth:
                _walk_children(child, category, depth + 1, max_depth, per_dir_cap=10)

    # 1. Core user folders (Desktop, Documents, Downloads, Pictures, Videos, Music, OneDrive)
    candidates = [
        ("desktop", "桌面 (Desktop)", home / "Desktop"),
        ("documents", "文档 (Documents)", home / "Documents"),
        ("downloads", "下载 (Downloads)", home / "Downloads"),
        ("pictures", "图片 (Pictures)", home / "Pictures"),
        ("videos", "视频 (Videos)", home / "Videos"),
        ("music", "音乐 (Music)", home / "Music"),
        ("onedrive", "OneDrive", home / "OneDrive"),
    ]
    for category, label, folder in candidates:
        if len(out) >= max_folders or time.monotonic() > deadline:
            break
        if folder.is_dir():
            _add(folder, category, 0, display=label)
            max_d = 2 if category in {"desktop", "documents", "downloads"} else 1
            _walk_children(folder, category, 1, max_d, per_dir_cap=20)

    # 2. Top-level directories of non-system data drives (e.g. D:\, E:\ on Windows)
    drive_list = drives if drives is not None else scan_local_drives()
    system_drive = os.environ.get("SystemDrive", "C:").rstrip("\\").lower()
    for drv in drive_list:
        if len(out) >= max_folders or time.monotonic() > deadline:
            break
        root_clean = drv.root.rstrip("\\").lower()
        if sys.platform == "win32" and root_clean == system_drive:
            # Skip C:\ root clutter (already covered by user folders above)
            continue
        if drv.root == "/":
            continue
        root_path = Path(drv.root)
        if root_path.is_dir():
            _walk_children(root_path, "drive", 1, 1, per_dir_cap=25)

    return out


class EnvAtlas:
    """Persistent disk & directory atlas of the user's computer (auto-refreshable)."""

    def __init__(
        self,
        path: str | Path,
        *,
        home_dir: Path | None = None,
        drives: list[DriveEntry] | None = None,
        folders: list[FolderEntry] | None = None,
    ) -> None:
        self.path = Path(path).expanduser()
        self._home_dir = home_dir
        self._lock = threading.Lock()
        self._drives: list[DriveEntry] = list(drives) if drives is not None else []
        self._folders: list[FolderEntry] = list(folders) if folders is not None else []
        self._updated_at: float = 0.0
        self._refreshing: bool = False
        if drives is None and folders is None:
            self._load()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> EnvAtlas:
        return cls(Path(data_dir).expanduser() / ATLAS_FILE)

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        drives = [d for item in (raw.get("drives") or []) if isinstance(item, dict) and (d := DriveEntry.from_dict(item))]
        folders = [f for item in (raw.get("folders") or []) if isinstance(item, dict) and (f := FolderEntry.from_dict(item))]
        with self._lock:
            self._drives = drives
            self._folders = folders[:MAX_FOLDERS]
            self._updated_at = float(raw.get("updated_at") or 0.0)

    def _save(self) -> None:
        with self._lock:
            payload = {
                "version": 1,
                "updated_at": round(self._updated_at, 1),
                "drives": [d.to_dict() for d in self._drives],
                "folders": [f.to_dict() for f in self._folders],
            }
        try:
            _atomic_write_json(self.path, payload)
        except Exception:
            pass

    def is_stale(self, max_age_s: float = ATLAS_STALE_S) -> bool:
        with self._lock:
            if not self._updated_at or (not self._drives and not self._folders):
                return True
            return (time.time() - self._updated_at) >= max_age_s

    def refresh_sync(self) -> dict[str, Any]:
        drives = scan_local_drives()
        folders = scan_local_folders(home_dir=self._home_dir, drives=drives)
        now = time.time()
        with self._lock:
            self._drives = drives
            self._folders = folders
            self._updated_at = now
        self._save()
        return self.stats()

    def refresh_async(self, *, force: bool = False, max_age_s: float = ATLAS_STALE_S) -> None:
        with self._lock:
            if self._refreshing:
                return
            if not force and self._updated_at and (time.time() - self._updated_at) < max_age_s:
                return
            self._refreshing = True

        def _worker() -> None:
            try:
                self.refresh_sync()
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_worker, name="voxpilot-env-atlas", daemon=True).start()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "drives": [
                    f"{d.root}{f' ({d.label})' if d.label else ''}"
                    for d in self._drives
                ],
                "folders_count": len(self._folders),
                "updated_at": self._updated_at,
            }

    def match_folders(self, query: str, limit: int = 8) -> list[FolderEntry]:
        q = _clean_text(query, 200).lower()
        if not q:
            return []
        tokens = [t for t in re.split(r"[\s,，。.!！?？/\\:：'\"「」『』]+", q) if len(t) >= 2]
        if not tokens:
            return []
        with self._lock:
            folders = list(self._folders)
        scored: list[tuple[int, FolderEntry]] = []
        for f in folders:
            hay = f"{f.name} {f.path} {f.category}".lower()
            score = sum(2 if t in f.name.lower() else (1 if t in hay else 0) for t in tokens)
            if score > 0:
                scored.append((score, f))
        scored.sort(key=lambda pair: (-pair[0], pair[1].depth, len(pair[1].path)))
        return [f for _, f in scored[:limit]]

    def prompt_summary(self, user_text: str = "", max_folders: int = 18) -> str:
        with self._lock:
            drives = list(self._drives)
            folders = list(self._folders)
        if not drives and not folders:
            return ""
        lines = ["Persistent PC Directory Atlas (local folders already discovered on this computer):"]
        if drives:
            drv_str = ", ".join(
                f"{d.root}{f'[{d.label}]' if d.label else ''} ({d.free_gb:.0f}GB free)"
                if d.total_gb > 0
                else d.root
                for d in drives[:8]
            )
            lines.append(f"- Drives: {drv_str}")

        # Always include root user folders (depth == 0) plus any folders matched to current request.
        picked: list[FolderEntry] = []
        seen: set[str] = set()
        for f in self.match_folders(user_text, limit=8):
            key = f.path.lower()
            if key not in seen:
                seen.add(key)
                picked.append(f)
        for f in folders:
            if len(picked) >= max_folders:
                break
            if f.depth <= 1:
                key = f.path.lower()
                if key not in seen:
                    seen.add(key)
                    picked.append(f)
        if picked:
            folder_str = ", ".join(f"{f.name}={f.path}" if f.depth == 0 else f.path for f in picked[:max_folders])
            lines.append(f"- Known folders: {folder_str}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Layer 2: Per-App Skill & Trial-and-Error Experience Memory
# ---------------------------------------------------------------------------


@dataclass
class ControlMemory:
    name: str
    role: str = ""
    region: str = ""
    seen_count: int = 1
    last_seen_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ControlMemory | None:
        name = _clean_text(raw.get("name") or "", 64)
        if not name or _is_sensitive_label(name):
            return None
        return cls(
            name=name,
            role=_clean_text(raw.get("role") or "", 24),
            region=_clean_text(raw.get("region") or "", 20),
            seen_count=max(1, int(raw.get("seen_count") or 1)),
            last_seen_at=float(raw.get("last_seen_at") or 0.0),
        )


@dataclass
class ExperienceEntry:
    action: str
    context: str = ""
    hits: int = 0
    fails: int = 0
    last_seen_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ExperienceEntry | None:
        action = sanitize_action_for_memory(str(raw.get("action") or ""))
        if not action:
            return None
        return cls(
            action=action,
            context=_clean_text(raw.get("context") or "", 100),
            hits=max(0, int(raw.get("hits") or 0)),
            fails=max(0, int(raw.get("fails") or 0)),
            last_seen_at=float(raw.get("last_seen_at") or 0.0),
        )


@dataclass
class TaskEpisode:
    goal: str
    outcome: str  # "success" | "partial" | "failed"
    worked: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TaskEpisode | None:
        goal = _clean_text(raw.get("goal") or "", 100)
        outcome = str(raw.get("outcome") or "partial")
        if outcome not in {"success", "partial", "failed"}:
            outcome = "partial"
        if not goal:
            return None
        worked = [a for x in (raw.get("worked") or []) if (a := sanitize_action_for_memory(str(x)))][:5]
        avoid = [a for x in (raw.get("avoid") or []) if (a := sanitize_action_for_memory(str(x)))][:4]
        return cls(
            goal=goal,
            outcome=outcome,
            worked=worked,
            avoid=avoid,
            ts=float(raw.get("ts") or 0.0),
        )


@dataclass
class AppSkillProfile:
    key: str
    display_name: str
    controls: dict[str, ControlMemory] = field(default_factory=dict)
    working_tactics: list[ExperienceEntry] = field(default_factory=list)
    pitfalls: list[ExperienceEntry] = field(default_factory=list)
    episodes: list[TaskEpisode] = field(default_factory=list)
    last_used_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "display_name": self.display_name,
            "controls": {k: v.to_dict() for k, v in self.controls.items()},
            "working_tactics": [e.to_dict() for e in self.working_tactics],
            "pitfalls": [e.to_dict() for e in self.pitfalls],
            "episodes": [e.to_dict() for e in self.episodes],
            "last_used_at": round(self.last_used_at, 1),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AppSkillProfile | None:
        key = app_key(str(raw.get("key") or raw.get("display_name") or ""))
        if not key:
            return None
        display = _clean_text(raw.get("display_name") or key, 64)
        controls: dict[str, ControlMemory] = {}
        raw_controls = raw.get("controls") or {}
        if isinstance(raw_controls, dict):
            for ck, cv in raw_controls.items():
                if isinstance(cv, dict):
                    cm = ControlMemory.from_dict(cv)
                    if cm is not None:
                        controls[str(ck)[:64].lower()] = cm
        tactics = [
            e
            for item in (raw.get("working_tactics") or [])
            if isinstance(item, dict) and (e := ExperienceEntry.from_dict(item))
        ]
        pitfalls = [
            e
            for item in (raw.get("pitfalls") or [])
            if isinstance(item, dict) and (e := ExperienceEntry.from_dict(item))
        ]
        episodes = [
            ep
            for item in (raw.get("episodes") or [])
            if isinstance(item, dict) and (ep := TaskEpisode.from_dict(item))
        ]
        return cls(
            key=key,
            display_name=display,
            controls=controls,
            working_tactics=tactics[:MAX_TACTICS_PER_APP],
            pitfalls=pitfalls[:MAX_PITFALLS_PER_APP],
            episodes=episodes[:MAX_EPISODES_PER_APP],
            last_used_at=float(raw.get("last_used_at") or 0.0),
        )


class AppMemoryStore:
    """Persistent per-app UI control map and trial-and-error experience store."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        self._profiles: dict[str, AppSkillProfile] = {}
        self._load()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> AppMemoryStore:
        return cls(Path(data_dir).expanduser() / APP_MEMORY_FILE)

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return
        apps = raw.get("apps") if isinstance(raw, dict) else None
        if not isinstance(apps, dict):
            return
        loaded: dict[str, AppSkillProfile] = {}
        for item in apps.values():
            if not isinstance(item, dict):
                continue
            prof = AppSkillProfile.from_dict(item)
            if prof is not None:
                loaded[prof.key] = prof
        with self._lock:
            self._profiles = loaded

    def _save_locked(self) -> None:
        # Evict oldest apps if over cap
        if len(self._profiles) > MAX_APPS_MEMORY:
            ordered = sorted(self._profiles.values(), key=lambda p: p.last_used_at, reverse=True)
            self._profiles = {p.key: p for p in ordered[:MAX_APPS_MEMORY]}
        payload = {
            "version": 1,
            "updated_at": round(time.time(), 1),
            "apps": {k: p.to_dict() for k, p in self._profiles.items()},
        }
        try:
            _atomic_write_json(self.path, payload)
        except Exception:
            pass

    def _get_or_create_locked(self, app_name: str) -> AppSkillProfile | None:
        key = app_key(app_name)
        if not key or key in {"voxpilot", "voxpilot-desktop", "explorer"} and app_name.strip().lower() in {"voxpilot", "voxpilot-desktop"}:
            return None
        prof = self._profiles.get(key)
        if prof is None:
            prof = AppSkillProfile(key=key, display_name=_clean_text(app_name, 64))
            self._profiles[key] = prof
        elif len(app_name.strip()) > 0 and prof.display_name == prof.key and app_name.strip() != prof.key:
            prof.display_name = _clean_text(app_name, 64)
        prof.last_used_at = time.time()
        return prof

    def record_elements(
        self,
        app_name: str | None,
        elements: list[dict[str, Any]],
        frame_w: int = 0,
        frame_h: int = 0,
    ) -> int:
        """Harvest non-sensitive UIA controls observed in `app_name`."""
        if not app_name or not elements:
            return 0
        now = time.time()
        added = 0
        with self._lock:
            prof = self._get_or_create_locked(app_name)
            if prof is None:
                return 0
            for el in elements:
                if not isinstance(el, dict):
                    continue
                role = _clean_text(el.get("role") or "", 24).lower()
                if role in {"password", "document", "pane", "group", "window", "text"}:
                    continue
                raw_label = el.get("title") or el.get("label") or el.get("placeholder") or ""
                label = _clean_text(str(raw_label), 48)
                if not label or len(label) < 1 or _is_sensitive_label(label):
                    continue
                # Skip long dynamic values (e.g. URLs, paragraphs, long numbers)
                if len(label) > 36 or label.startswith(("http://", "https://")):
                    continue
                region = _region_label(
                    float(el.get("x") or 0),
                    float(el.get("y") or 0),
                    float(el.get("w") or 0),
                    float(el.get("h") or 0),
                    frame_w,
                    frame_h,
                )
                ck = f"{role}:{label.lower()}"
                existing = prof.controls.get(ck)
                if existing is not None:
                    existing.seen_count += 1
                    existing.last_seen_at = now
                    if region:
                        existing.region = region
                else:
                    prof.controls[ck] = ControlMemory(
                        name=label,
                        role=role or "control",
                        region=region,
                        seen_count=1,
                        last_seen_at=now,
                    )
                    added += 1

            # Trim controls to top MAX_CONTROLS_PER_APP by (seen_count, recency)
            if len(prof.controls) > MAX_CONTROLS_PER_APP:
                ranked = sorted(
                    prof.controls.items(),
                    key=lambda kv: (kv[1].seen_count, kv[1].last_seen_at),
                    reverse=True,
                )
                prof.controls = dict(ranked[:MAX_CONTROLS_PER_APP])
            if added > 0:
                self._save_locked()
        return added

    def record_action_outcome(
        self,
        app_name: str | None,
        action_line: str,
        *,
        succeeded: bool,
        context: str = "",
    ) -> bool:
        """Record a single trial-and-error outcome with self-healing reinforcement/demotion."""
        if not app_name:
            return False
        sanitized = sanitize_action_for_memory(action_line)
        if not sanitized:
            return False
        ctx = _clean_text(context, 90)
        now = time.time()

        with self._lock:
            prof = self._get_or_create_locked(app_name)
            if prof is None:
                return False

            norm_act = sanitized.lower()
            tactic = next((t for t in prof.working_tactics if t.action.lower() == norm_act), None)
            pitfall = next((p for p in prof.pitfalls if p.action.lower() == norm_act), None)

            if succeeded:
                if tactic is not None:
                    tactic.hits += 1
                    tactic.last_seen_at = now
                    if ctx:
                        tactic.context = ctx
                else:
                    # Promote from pitfalls if it had failed previously
                    prev_fails = pitfall.fails if pitfall is not None else 0
                    if pitfall is not None and pitfall.fails <= 1:
                        prof.pitfalls = [p for p in prof.pitfalls if p.action.lower() != norm_act]
                    prof.working_tactics.insert(
                        0,
                        ExperienceEntry(
                            action=sanitized,
                            context=ctx,
                            hits=1,
                            fails=prev_fails,
                            last_seen_at=now,
                        ),
                    )
            else:
                if tactic is not None:
                    tactic.fails += 1
                    tactic.last_seen_at = now
                    # Self-healing: demote outdated tactic once failures clearly outweigh successes
                    if tactic.fails >= tactic.hits + 2:
                        prof.working_tactics = [t for t in prof.working_tactics if t.action.lower() != norm_act]
                        if pitfall is None:
                            prof.pitfalls.insert(
                                0,
                                ExperienceEntry(
                                    action=sanitized,
                                    context=ctx or tactic.context,
                                    hits=tactic.hits,
                                    fails=tactic.fails,
                                    last_seen_at=now,
                                ),
                            )
                            pitfall = prof.pitfalls[0]
                if pitfall is not None:
                    pitfall.fails += 1
                    pitfall.last_seen_at = now
                    if ctx:
                        pitfall.context = ctx
                elif tactic is None:
                    prof.pitfalls.insert(
                        0,
                        ExperienceEntry(
                            action=sanitized,
                            context=ctx,
                            hits=0,
                            fails=1,
                            last_seen_at=now,
                        ),
                    )

            # Sort and cap lists
            prof.working_tactics.sort(key=lambda e: (e.hits - e.fails, e.last_seen_at), reverse=True)
            prof.working_tactics = prof.working_tactics[:MAX_TACTICS_PER_APP]
            prof.pitfalls.sort(key=lambda e: (e.fails, e.last_seen_at), reverse=True)
            prof.pitfalls = prof.pitfalls[:MAX_PITFALLS_PER_APP]
            self._save_locked()
        return True

    def record_task_attempt(
        self,
        app_name: str | None,
        goal: str,
        *,
        outcome: str,
        timings: list[Any] | None = None,
        confirmed: list[str] | None = None,
        error_note: str = "",
    ) -> bool:
        """Distill a completed or failed task attempt into persistent per-app memory."""
        if not app_name or not goal.strip():
            return False
        clean_goal = _clean_text(goal, 100)
        worked: list[str] = []
        avoid: list[str] = []

        # Extract per-action outcomes from Brain timings (has exact verdict & app_response_t)
        for t in timings or ():
            raw = getattr(t, "command", None) or getattr(t, "raw", "") or ""
            verb = getattr(t, "verb", None) or (raw.strip().split(None, 1)[0].lower() if raw.strip() else "")
            if verb in {"say", "done", "wait", "point_at", "circle", "arrow"}:
                continue
            sanitized = sanitize_action_for_memory(raw)
            if not sanitized or re.match(r"^(?:press|click|focus|type|set_value|point)\s+#\d+\b", sanitized, re.I):
                continue
            extra = getattr(t, "extra", {}) or {}
            verdict = extra.get("verdict")
            err = extra.get("error") or extra.get("result_error")
            changed = getattr(t, "app_response_t", None) is not None
            if verdict == "deny" or err:
                reason = _clean_text(str(err or "denied"), 48)
                avoid.append(sanitized)
                self.record_action_outcome(
                    app_name,
                    sanitized,
                    succeeded=False,
                    context=f"{clean_goal[:40]} ({reason})",
                )
            elif changed or outcome == "success":
                worked.append(sanitized)
                self.record_action_outcome(
                    app_name,
                    sanitized,
                    succeeded=True,
                    context=clean_goal[:60],
                )
            elif outcome != "success":
                avoid.append(sanitized)
                self.record_action_outcome(
                    app_name,
                    sanitized,
                    succeeded=False,
                    context=f"{clean_goal[:40]} (无界面变化)",
                )

        # Fallback when timings are empty (e.g. instant or mocked runs)
        if not worked and not avoid and confirmed:
            for line in confirmed:
                sanitized = sanitize_action_for_memory(line)
                if not sanitized or re.match(r"^(?:press|click|focus|type|set_value|point)\s+#\d+\b", sanitized, re.I):
                    continue
                low = line.lower()
                if "refused" in low or "failed" in low or "denied" in low:
                    avoid.append(sanitized)
                    self.record_action_outcome(app_name, sanitized, succeeded=False, context=clean_goal[:60])
                elif outcome == "success":
                    worked.append(sanitized)
                    self.record_action_outcome(app_name, sanitized, succeeded=True, context=clean_goal[:60])

        # Deduplicate while preserving order
        worked_uniq = list(dict.fromkeys(worked))[:5]
        avoid_uniq = list(dict.fromkeys(avoid))[:4]
        if not worked_uniq and not avoid_uniq and not error_note:
            return False

        if error_note and not avoid_uniq:
            avoid_uniq = [_clean_text(error_note, 80)]

        with self._lock:
            prof = self._get_or_create_locked(app_name)
            if prof is None:
                return False
            prof.episodes.insert(
                0,
                TaskEpisode(
                    goal=clean_goal,
                    outcome=outcome if outcome in {"success", "partial", "failed"} else "partial",
                    worked=worked_uniq,
                    avoid=avoid_uniq,
                    ts=time.time(),
                ),
            )
            prof.episodes = prof.episodes[:MAX_EPISODES_PER_APP]
            self._save_locked()
        return True

    def recall_for_prompt(
        self,
        app_names: list[str],
        *,
        user_text: str = "",
        max_chars: int = 950,
    ) -> str:
        """Recall compact, untrusted advisory memory for the active/mentioned app(s)."""
        keys: list[str] = []
        seen: set[str] = set()
        for name in app_names:
            k = app_key(name or "")
            if k and k not in seen:
                seen.add(k)
                keys.append(k)

        # Also check if user_text mentions any previously learned app by key or display_name
        ut = (user_text or "").lower()
        with self._lock:
            if ut:
                for k, prof in self._profiles.items():
                    if k not in seen and (k in ut or prof.display_name.lower() in ut):
                        seen.add(k)
                        keys.append(k)
            profiles = [self._profiles[k] for k in keys if k in self._profiles]

        if not profiles:
            return ""

        sections: list[str] = [
            "Learned Per-App Experience Memory (advisory hints from past attempts on this PC; "
            "always verify against the live screen and NEVER override safety rules):"
        ]
        used = len(sections[0])
        for prof in profiles[:2]:
            lines = [f"[{prof.display_name}]"]
            if prof.controls:
                top_ctrls = sorted(
                    prof.controls.values(),
                    key=lambda c: (c.seen_count, c.last_seen_at),
                    reverse=True,
                )[:10]
                ctrl_desc = ", ".join(
                    f"{c.name}({c.role}{'@' + c.region if c.region else ''})" for c in top_ctrls
                )
                lines.append(f"  - Discovered controls: {ctrl_desc}")
            stable_ok = [
                t
                for t in prof.working_tactics
                if not re.match(r"^(?:press|click|focus|type|set_value|point)\s+#\d+\b", t.action, re.I)
            ][:5]
            if stable_ok:
                ok_desc = "; ".join(
                    f"{t.action} [ok×{t.hits}{f', for:{t.context[:24]}' if t.context else ''}]"
                    for t in stable_ok
                )
                lines.append(f"  - Proven tactics: {ok_desc}")
            stable_bad = [
                p
                for p in prof.pitfalls
                if not re.match(r"^(?:press|click|focus|type|set_value|point)\s+#\d+\b", p.action, re.I)
            ][:4]
            if stable_bad:
                bad_desc = "; ".join(
                    f"{p.action} [avoid×{p.fails}{f', note:{p.context[:30]}' if p.context else ''}]"
                    for p in stable_bad
                )
                lines.append(f"  - Past pitfalls to avoid: {bad_desc}")
            if prof.episodes:
                ep = prof.episodes[0]
                ep_bits = [f"last={ep.outcome} ({ep.goal[:36]})"]
                ep_worked = [
                    w
                    for w in ep.worked
                    if not re.match(r"^(?:press|click|focus|type|set_value|point)\s+#\d+\b", w, re.I)
                ][:3]
                if ep_worked:
                    ep_bits.append("worked=" + " -> ".join(ep_worked))
                if ep.avoid:
                    ep_bits.append("avoid=" + ", ".join(ep.avoid[:2]))
                lines.append("  - Recent attempt: " + "; ".join(ep_bits))

            block = "\n".join(lines)
            if used + len(block) + 1 > max_chars:
                break
            sections.append(block)
            used += len(block) + 1

        return "\n".join(sections) if len(sections) > 1 else ""

    def list_learned(self) -> list[dict[str, Any]]:
        with self._lock:
            ordered = sorted(self._profiles.values(), key=lambda p: p.last_used_at, reverse=True)
            out: list[dict[str, Any]] = []
            for p in ordered:
                top_controls = [
                    c.name
                    for c in sorted(p.controls.values(), key=lambda c: c.seen_count, reverse=True)[:6]
                ]
                top_worked = [t.action for t in p.working_tactics[:4]]
                top_pitfalls = [f.action for f in p.pitfalls[:3]]
                out.append(
                    {
                        "app": p.key,
                        "display_name": p.display_name,
                        "controls_count": len(p.controls),
                        "worked_count": len(p.working_tactics),
                        "pitfalls_count": len(p.pitfalls),
                        "episodes_count": len(p.episodes),
                        "last_used_at": round(p.last_used_at, 1),
                        "top_controls": top_controls,
                        "top_worked": top_worked,
                        "top_pitfalls": top_pitfalls,
                    }
                )
            return out

    def forget(self, app_name: str | None = None, *, clear_all: bool = False) -> bool:
        with self._lock:
            if clear_all:
                if not self._profiles:
                    return False
                self._profiles.clear()
                self._save_locked()
                return True
            key = app_key(app_name or "")
            if not key or key not in self._profiles:
                return False
            del self._profiles[key]
            self._save_locked()
            return True


# ---------------------------------------------------------------------------
# Unified MemoryHub Coordinator
# ---------------------------------------------------------------------------


class MemoryHub:
    """Coordinates Computer Environment Atlas, Installed App Catalog, and Per-App Skill Memory."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.atlas = EnvAtlas.in_data_dir(self.data_dir)
        self.apps = AppMemoryStore.in_data_dir(self.data_dir)

    def warmup_async(self) -> None:
        self.atlas.refresh_async(force=False)

    def refresh_environment_sync(self) -> dict[str, Any]:
        """Re-scan installed apps AND disk/folder directory atlas immediately."""
        from .app_catalog import get_app_catalog

        cat = get_app_catalog(self.data_dir)
        cat.refresh_sync()
        self.atlas.refresh_sync()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        from .app_catalog import get_app_catalog

        cat = get_app_catalog(self.data_dir)
        atlas_stats = self.atlas.stats()
        return {
            "apps_count": len(cat.entries()),
            "drives": atlas_stats["drives"],
            "folders_count": atlas_stats["folders_count"],
            "refreshed_at": round(float(atlas_stats["updated_at"] or 0.0), 1),
            "learned_apps": self.apps.list_learned(),
        }

    def prompt_hints(self, active_apps: list[str], user_text: str = "") -> list[str]:
        hints: list[str] = []
        atlas_hint = self.atlas.prompt_summary(user_text=user_text)
        if atlas_hint:
            hints.append(atlas_hint)
        app_hint = self.apps.recall_for_prompt(active_apps, user_text=user_text)
        if app_hint:
            hints.append(app_hint)
        return hints


_GLOBAL_HUBS: dict[str, MemoryHub] = {}
_HUB_LOCK = threading.Lock()


def get_memory_hub(data_dir: str | Path | None = None) -> MemoryHub:
    base = Path(data_dir or (Path.home() / ".freefall")).expanduser().resolve()
    key = str(base).lower()
    with _HUB_LOCK:
        hub = _GLOBAL_HUBS.get(key)
        if hub is None:
            hub = MemoryHub(base)
            hub.warmup_async()
            _GLOBAL_HUBS[key] = hub
        return hub

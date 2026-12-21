"""Read-only local browser bookmarks indexer (Edge & Chrome) — Tier-2 fallback behind local apps.

Why Tier-2:
- Users often have hundreds or thousands of browser bookmarks, so we NEVER dump the whole
  bookmark list into the model prompt.
- Instead, VoxPilot indexes local Edge/Chrome bookmarks on disk (read-only, stripping sensitive
  query parameters like tokens/codes) and performs fast on-demand fuzzy lookup ONLY when no
  installed local desktop app matches the user's request.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .fuzzy_match import fuzzy_score, normalize_entity

BOOKMARKS_FILE = "bookmarks-index.json"
BOOKMARKS_STALE_S = 3.5 * 3600.0
MAX_BOOKMARKS = 2000

_SENSITIVE_QUERY_KEYS = ("token", "key", "secret", "auth", "code", "sig", "password", "passwd", "session", "sid")


def sanitize_bookmark_url(raw_url: str) -> str | None:
    """Keep only safe http/https URLs and strip query strings that may contain secrets/tokens."""
    s = (raw_url or "").strip()
    if not s or len(s) > 512:
        return None
    try:
        parts = urlsplit(s)
    except Exception:
        return None
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    query = parts.query
    if query:
        low_q = query.lower()
        if any(f"{k}=" in low_q for k in _SENSITIVE_QUERY_KEYS) or len(query) > 120:
            query = ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


@dataclass(frozen=True)
class BookmarkEntry:
    title: str
    url: str
    host: str
    browser: str = ""
    folder: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BookmarkEntry | None:
        title = str(raw.get("title") or "").strip()[:120]
        url = sanitize_bookmark_url(str(raw.get("url") or ""))
        if not title or not url:
            return None
        host = str(raw.get("host") or "").strip() or (urlsplit(url).hostname or "")
        return cls(
            title=title,
            url=url,
            host=host[:120],
            browser=str(raw.get("browser") or "")[:24],
            folder=str(raw.get("folder") or "")[:80],
        )


def _walk_chromium_bookmark_node(node: Any, browser: str, folder: str, out: list[BookmarkEntry]) -> None:
    if len(out) >= MAX_BOOKMARKS or not isinstance(node, dict):
        return
    ntype = node.get("type")
    if ntype == "url":
        title = str(node.get("name") or "").strip()[:120]
        url = sanitize_bookmark_url(str(node.get("url") or ""))
        if title and url:
            host = (urlsplit(url).hostname or "").lower()
            out.append(BookmarkEntry(title=title, url=url, host=host, browser=browser, folder=folder[:80]))
        return
    children = node.get("children")
    if isinstance(children, list):
        sub_folder = str(node.get("name") or folder).strip() or folder
        for ch in children:
            _walk_chromium_bookmark_node(ch, browser, sub_folder, out)


def parse_chromium_bookmarks_file(path: Path, browser: str) -> list[BookmarkEntry]:
    """Parse a Chromium/Edge JSON Bookmarks file safely (read-only)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    roots = data.get("roots") if isinstance(data, dict) else None
    if not isinstance(roots, dict):
        return []
    out: list[BookmarkEntry] = []
    for root_name, root_node in roots.items():
        if isinstance(root_node, dict):
            _walk_chromium_bookmark_node(root_node, browser, str(root_name), out)
    return out


def discover_windows_bookmark_files() -> list[tuple[str, Path]]:
    """Locate local Edge and Chrome bookmark files on Windows (Default + Profile 1..3)."""
    if sys.platform != "win32":
        return []
    local_app = os.environ.get("LOCALAPPDATA")
    if not local_app:
        return []
    base = Path(local_app)
    roots = [
        ("Microsoft Edge", base / "Microsoft" / "Edge" / "User Data"),
        ("Google Chrome", base / "Google" / "Chrome" / "User Data"),
    ]
    found: list[tuple[str, Path]] = []
    for browser, user_data in roots:
        if not user_data.is_dir():
            continue
        for prof in ("Default", "Profile 1", "Profile 2", "Profile 3"):
            bm = user_data / prof / "Bookmarks"
            if bm.is_file():
                found.append((browser, bm))
    return found


def scan_local_bookmarks() -> list[BookmarkEntry]:
    """Scan local browser bookmarks (read-only, deduplicated by URL)."""
    seen_urls: set[str] = set()
    out: list[BookmarkEntry] = []
    for browser, path in discover_windows_bookmark_files():
        for entry in parse_chromium_bookmarks_file(path, browser):
            key = entry.url.rstrip("/").lower()
            if key in seen_urls:
                continue
            seen_urls.add(key)
            out.append(entry)
            if len(out) >= MAX_BOOKMARKS:
                return out
    return out


class BookmarkIndex:
    """Disk-cached local browser bookmark index with on-demand fuzzy search (Tier-2 fallback)."""

    def __init__(self, path: str | Path, *, entries: list[BookmarkEntry] | None = None) -> None:
        self.path = Path(path).expanduser()
        self._lock = threading.Lock()
        self._entries: list[BookmarkEntry] = list(entries) if entries is not None else []
        self._updated_at: float = 0.0
        self._refreshing: bool = False
        if entries is None:
            self._load()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> BookmarkIndex:
        return cls(Path(data_dir).expanduser() / BOOKMARKS_FILE)

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        loaded: list[BookmarkEntry] = []
        for item in raw.get("bookmarks") or []:
            if isinstance(item, dict):
                ent = BookmarkEntry.from_dict(item)
                if ent is not None:
                    loaded.append(ent)
        with self._lock:
            self._entries = loaded[:MAX_BOOKMARKS]
            self._updated_at = float(raw.get("updated_at") or 0.0)

    def _save(self, entries: list[BookmarkEntry]) -> None:
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(
                        {
                            "version": 1,
                            "updated_at": round(time.time(), 1),
                            "bookmarks": [e.to_dict() for e in entries[:MAX_BOOKMARKS]],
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

    def entries(self) -> list[BookmarkEntry]:
        with self._lock:
            return list(self._entries)

    def count(self) -> int:
        with self._lock:
            return len(self._entries)

    def updated_at(self) -> float:
        with self._lock:
            return self._updated_at

    def refresh_sync(self) -> list[BookmarkEntry]:
        scanned = scan_local_bookmarks() if sys.platform == "win32" else []
        now = time.time()
        with self._lock:
            if scanned:
                self._entries = scanned
            self._updated_at = now
        if scanned:
            self._save(scanned)
        return self.entries()

    def refresh_async(self, *, min_interval_s: float = BOOKMARKS_STALE_S) -> None:
        if sys.platform != "win32":
            return
        with self._lock:
            if self._refreshing or (self._updated_at and time.time() - self._updated_at < min_interval_s):
                return
            self._refreshing = True

        def _worker() -> None:
            try:
                self.refresh_sync()
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_worker, name="voxpilot-bookmarks", daemon=True).start()

    def search(self, query: str, *, limit: int = 3, min_score: float = 0.70) -> list[tuple[BookmarkEntry, float]]:
        """On-demand fuzzy search over local bookmarks (never dumps full list into prompts)."""
        nq = normalize_entity(query)
        if len(nq) < 2:
            return []
        hits: list[tuple[float, BookmarkEntry]] = []
        for ent in self.entries():
            host_core = ent.host.removeprefix("www.").split(".")[0] if ent.host else ""
            s_title = fuzzy_score(query, ent.title)
            s_host = fuzzy_score(query, host_core) if len(host_core) >= 2 else 0.0
            score = max(s_title, s_host)
            if score >= min_score:
                hits.append((score, ent))
        hits.sort(key=lambda pair: (-pair[0], len(pair[1].title)))
        return [(ent, round(score, 3)) for score, ent in hits[: max(1, limit)]]

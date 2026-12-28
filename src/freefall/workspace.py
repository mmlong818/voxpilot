"""Encrypted local SQLite task workspace, per-task VFS files, and recording index.

Inspired by Skydive's local SQLite workspace (`tasks`, `files`, `history_items`, DPAPI key sealing):
- Pure Python stdlib (`sqlite3`, `hashlib`, `hmac`, `secrets`, `ctypes` DPAPI on Windows) — zero extra deps.
- Master 256-bit key is sealed with Windows DPAPI (`CryptProtectData`) on win32 or `0o600` key file on POSIX.
- All task metadata, VFS scratchpad files, and history payloads are authenticated-encrypted at rest
  (versioned HMAC-SHA256 + SHA-256 CTR stream cipher) AND pre-redacted so secrets never persist.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import struct
import sys
import time
from pathlib import Path
from typing import Any

from .checkpoint import sanitize_checkpoint_text

WORKSPACE_DB_FILE = "workspace.sqlite3"
WORKSPACE_KEY_FILE = "workspace.key"
WORKSPACE_DPAPI_KEY_FILE = "workspace.key.dpapi"
MAX_VFS_FILE_BYTES = 128 * 1024
MAX_HISTORY_ITEMS = 400
DEFAULT_RETENTION_S = 30 * 24 * 3600

_MAGIC = b"VPW1"
_WIN_RESERVED_RE = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


def _dpapi_protect(raw: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        buf = ctypes.create_string_buffer(raw, len(raw))
        in_blob = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = DATA_BLOB()
        # CRYPTPROTECT_UI_FORBIDDEN = 0x1
        if not crypt32.CryptProtectData(
            ctypes.byref(in_blob), "VoxPilotWorkspaceKey", None, None, None, 0x1, ctypes.byref(out_blob)
        ):
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


def _dpapi_unprotect(blob: bytes) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        buf = ctypes.create_string_buffer(blob, len(blob))
        in_blob = DATA_BLOB(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        out_blob = DATA_BLOB()
        if not crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, None, None, None, 0x1, ctypes.byref(out_blob)
        ):
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except Exception:
        return None


class _LocalVaultCipher:
    """Stdlib authenticated encryption (HMAC-SHA256 CTR + Encrypt-then-MAC)."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.dpapi_backed = False
        master = self._load_or_create_key()
        self._enc_key = hmac.new(master, b"voxpilot-workspace-enc-v1", hashlib.sha256).digest()
        self._mac_key = hmac.new(master, b"voxpilot-workspace-mac-v1", hashlib.sha256).digest()

    def _load_or_create_key(self) -> bytes:
        dpapi_path = self.data_dir / WORKSPACE_DPAPI_KEY_FILE
        plain_path = self.data_dir / WORKSPACE_KEY_FILE
        if sys.platform == "win32" and dpapi_path.exists():
            raw = _dpapi_unprotect(dpapi_path.read_bytes())
            if raw and len(raw) == 32:
                self.dpapi_backed = True
                return raw
        if plain_path.exists():
            try:
                raw = base64.b64decode(plain_path.read_text(encoding="ascii").strip())
                if len(raw) == 32:
                    return raw
            except Exception:
                pass
        key = secrets.token_bytes(32)
        if sys.platform == "win32":
            sealed = _dpapi_protect(key)
            if sealed is not None:
                dpapi_path.write_bytes(sealed)
                self.dpapi_backed = True
                return key
        plain_path.write_text(base64.b64encode(key).decode("ascii"), encoding="ascii")
        try:
            os.chmod(plain_path, 0o600)
        except OSError:
            pass
        return key

    def _keystream(self, nonce: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            block = hmac.new(self._enc_key, nonce + struct.pack(">I", counter), hashlib.sha256).digest()
            out.extend(block)
            counter += 1
        return bytes(out[:length])

    def seal(self, plaintext: bytes) -> bytes:
        nonce = secrets.token_bytes(16)
        ks = self._keystream(nonce, len(plaintext))
        ct = bytes(a ^ b for a, b in zip(plaintext, ks))
        header = _MAGIC + nonce + ct
        tag = hmac.new(self._mac_key, header, hashlib.sha256).digest()
        return header + tag

    def open(self, blob: bytes) -> bytes:
        if not isinstance(blob, (bytes, bytearray)) or len(blob) < len(_MAGIC) + 16 + 32:
            raise ValueError("corrupted sealed blob")
        if blob[:4] != _MAGIC:
            raise ValueError("unknown sealed blob version")
        body = bytes(blob[:-32])
        tag = bytes(blob[-32:])
        expected = hmac.new(self._mac_key, body, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            raise ValueError("workspace authentication tag mismatch")
        nonce = body[4:20]
        ct = body[20:]
        ks = self._keystream(nonce, len(ct))
        return bytes(a ^ b for a, b in zip(ct, ks))


def normalize_vfs_path(path: str) -> str:
    """Validate and normalize a virtual task file path (e.g. `notes.md`, `task1/summary.txt`)."""
    raw = str(path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or ":" in raw or "\x00" in raw:
        raise ValueError("invalid VFS path")
    parts = [p for p in raw.split("/") if p]
    if not parts or len(parts) > 4:
        raise ValueError("VFS path must have 1-4 path segments")
    clean_parts: list[str] = []
    for seg in parts:
        if seg in (".", "..") or _WIN_RESERVED_RE.match(seg):
            raise ValueError(f"forbidden VFS path segment: {seg!r}")
        if not re.fullmatch(r"[A-Za-z0-9._\-\u4e00-\u9fff ]{1,64}", seg):
            raise ValueError(f"unsupported characters in VFS segment: {seg!r}")
        clean_parts.append(seg.strip())
    return "/".join(clean_parts)


class EncryptedTaskWorkspace:
    """Encrypted SQLite store for tasks, virtual scratchpad files (VFS), history, and recordings."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db_path = self.data_dir / WORKSPACE_DB_FILE
        self._cipher = _LocalVaultCipher(self.data_dir)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        self._init_schema()

    @classmethod
    def in_data_dir(cls, data_dir: Path | str) -> "EncryptedTaskWorkspace":
        return cls(data_dir)

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    metadata_sealed BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_files (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    revision INTEGER NOT NULL DEFAULT 1,
                    content_sealed BLOB NOT NULL,
                    byte_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS history_items (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    payload_sealed BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS recordings (
                    id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    mp4_path TEXT NOT NULL DEFAULT '',
                    frame_count INTEGER NOT NULL DEFAULT 0,
                    duration_s REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_history_created ON history_items(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_task_files_task ON task_files(task_id);
                CREATE INDEX IF NOT EXISTS idx_recordings_created ON recordings(created_at DESC);
                """
            )

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass

    @property
    def dpapi_backed(self) -> bool:
        return self._cipher.dpapi_backed

    # ------------------------------------------------------------------ tasks
    def upsert_task(
        self,
        task_id: str,
        *,
        title: str,
        status: str,
        summary: str = "",
        evidence: str = "",
        steps_count: int = 0,
    ) -> dict[str, Any]:
        now = time.time()
        clean_title = sanitize_checkpoint_text(title, limit=200) or "Untitled task"
        meta = {
            "summary": sanitize_checkpoint_text(summary, limit=400),
            "evidence": sanitize_checkpoint_text(evidence, limit=240),
            "steps_count": max(0, int(steps_count)),
        }
        sealed = self._cipher.seal(json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        with self._conn:
            row = self._conn.execute("SELECT created_at FROM tasks WHERE id = ?", (str(task_id),)).fetchone()
            created = float(row["created_at"]) if row else now
            self._conn.execute(
                """
                INSERT INTO tasks(id, title, status, created_at, updated_at, metadata_sealed)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title=excluded.title,
                    status=excluded.status,
                    updated_at=excluded.updated_at,
                    metadata_sealed=excluded.metadata_sealed
                """,
                (str(task_id), clean_title, str(status)[:32], created, now, sealed),
            )
        return {
            "id": str(task_id),
            "title": clean_title,
            "status": str(status)[:32],
            "summary": meta["summary"],
            "evidence": meta["evidence"],
            "steps_count": meta["steps_count"],
            "created_at": created,
            "updated_at": now,
        }

    def list_tasks(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, title, status, created_at, updated_at, metadata_sealed FROM tasks ORDER BY updated_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(self._cipher.open(r["metadata_sealed"]).decode("utf-8"))
            except Exception:
                meta = {}
            out.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "status": r["status"],
                    "summary": str(meta.get("summary") or ""),
                    "evidence": str(meta.get("evidence") or ""),
                    "steps_count": int(meta.get("steps_count") or 0),
                    "created_at": float(r["created_at"]),
                    "updated_at": float(r["updated_at"]),
                }
            )
        return out

    # -------------------------------------------------------------- VFS files
    def write_file(self, path: str, content: str, *, task_id: str = "global") -> dict[str, Any]:
        norm = normalize_vfs_path(path)
        sanitized = sanitize_checkpoint_text(content, limit=MAX_VFS_FILE_BYTES)
        raw_bytes = sanitized.encode("utf-8")
        if len(raw_bytes) > MAX_VFS_FILE_BYTES:
            raise ValueError(f"VFS file exceeds {MAX_VFS_FILE_BYTES} bytes")
        sealed = self._cipher.seal(raw_bytes)
        now = time.time()
        with self._conn:
            row = self._conn.execute("SELECT id, revision FROM task_files WHERE path = ?", (norm,)).fetchone()
            fid = str(row["id"]) if row else f"vf_{secrets.token_hex(6)}"
            rev = int(row["revision"]) + 1 if row else 1
            self._conn.execute(
                """
                INSERT INTO task_files(id, task_id, path, revision, content_sealed, byte_count, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    task_id=excluded.task_id,
                    revision=excluded.revision,
                    content_sealed=excluded.content_sealed,
                    byte_count=excluded.byte_count,
                    updated_at=excluded.updated_at
                """,
                (fid, str(task_id)[:64], norm, rev, sealed, len(raw_bytes), now),
            )
        return {
            "id": fid,
            "task_id": str(task_id)[:64],
            "path": norm,
            "revision": rev,
            "byte_count": len(raw_bytes),
            "updated_at": now,
            "preview": sanitized[:200],
        }

    def read_file(self, path: str) -> str | None:
        norm = normalize_vfs_path(path)
        row = self._conn.execute("SELECT content_sealed FROM task_files WHERE path = ?", (norm,)).fetchone()
        if not row:
            return None
        return self._cipher.open(row["content_sealed"]).decode("utf-8")

    def list_files(self, *, task_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if task_id:
            rows = self._conn.execute(
                "SELECT id, task_id, path, revision, content_sealed, byte_count, updated_at FROM task_files WHERE task_id = ? ORDER BY updated_at DESC LIMIT ?",
                (str(task_id), max(1, int(limit))),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, task_id, path, revision, content_sealed, byte_count, updated_at FROM task_files ORDER BY updated_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                text = self._cipher.open(r["content_sealed"]).decode("utf-8")
            except Exception:
                text = ""
            out.append(
                {
                    "id": r["id"],
                    "task_id": r["task_id"],
                    "path": r["path"],
                    "revision": int(r["revision"]),
                    "byte_count": int(r["byte_count"]),
                    "updated_at": float(r["updated_at"]),
                    "preview": text[:200],
                    "content": text[:8000],
                }
            )
        return out

    def delete_file(self, path: str) -> bool:
        norm = normalize_vfs_path(path)
        with self._conn:
            cur = self._conn.execute("DELETE FROM task_files WHERE path = ?", (norm,))
            return cur.rowcount > 0

    # ---------------------------------------------------------------- history
    def append_history(
        self,
        *,
        task_id: str,
        role: str,
        kind: str,
        text: str,
        retention_s: float = DEFAULT_RETENTION_S,
    ) -> str:
        now = time.time()
        hid = f"hi_{secrets.token_hex(6)}"
        payload = {"text": sanitize_checkpoint_text(text, limit=600)}
        sealed = self._cipher.seal(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO history_items(id, task_id, role, kind, created_at, expires_at, payload_sealed)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (hid, str(task_id)[:64], str(role)[:24], str(kind)[:32], now, now + max(60.0, retention_s), sealed),
            )
            self._conn.execute(
                """
                DELETE FROM history_items
                WHERE expires_at < ?
                   OR id NOT IN (SELECT id FROM history_items ORDER BY created_at DESC LIMIT ?)
                """,
                (now, MAX_HISTORY_ITEMS),
            )
        return hid

    def search_history(self, query: str = "", *, limit: int = 30) -> list[dict[str, Any]]:
        q = str(query or "").strip().lower()
        rows = self._conn.execute(
            "SELECT id, task_id, role, kind, created_at, payload_sealed FROM history_items ORDER BY created_at DESC LIMIT ?",
            (MAX_HISTORY_ITEMS,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                body = json.loads(self._cipher.open(r["payload_sealed"]).decode("utf-8"))
            except Exception:
                continue
            txt = str(body.get("text") or "")
            if q and q not in txt.lower() and q not in str(r["task_id"]).lower():
                continue
            out.append(
                {
                    "id": r["id"],
                    "task_id": r["task_id"],
                    "role": r["role"],
                    "kind": r["kind"],
                    "text": txt,
                    "created_at": float(r["created_at"]),
                }
            )
            if len(out) >= limit:
                break
        return out

    # ------------------------------------------------------------- recordings
    def register_recording(
        self,
        *,
        recording_id: str,
        task_id: str,
        title: str,
        file_path: str,
        mp4_path: str = "",
        frame_count: int = 0,
        duration_s: float = 0.0,
        created_at: float | None = None,
    ) -> dict[str, Any]:
        now = float(created_at if created_at is not None else time.time())
        clean_title = sanitize_checkpoint_text(title, limit=160) or "Task recording"
        with self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO recordings(id, task_id, title, file_path, mp4_path, frame_count, duration_s, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(recording_id),
                    str(task_id)[:64],
                    clean_title,
                    str(file_path),
                    str(mp4_path or ""),
                    max(0, int(frame_count)),
                    max(0.0, float(duration_s)),
                    now,
                ),
            )
        return {
            "id": str(recording_id),
            "task_id": str(task_id)[:64],
            "title": clean_title,
            "file_path": str(file_path),
            "mp4_path": str(mp4_path or ""),
            "frame_count": max(0, int(frame_count)),
            "duration_s": round(max(0.0, float(duration_s)), 1),
            "created_at": now,
        }

    def list_recordings(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, task_id, title, file_path, mp4_path, frame_count, duration_s, created_at FROM recordings ORDER BY created_at DESC LIMIT ?",
            (max(1, int(limit)),),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "task_id": r["task_id"],
                    "title": r["title"],
                    "file_path": r["file_path"],
                    "mp4_path": r["mp4_path"],
                    "frame_count": int(r["frame_count"]),
                    "duration_s": round(float(r["duration_s"]), 1),
                    "created_at": float(r["created_at"]),
                    "exists": Path(r["file_path"]).exists() or (bool(r["mp4_path"]) and Path(r["mp4_path"]).exists()),
                }
            )
        return out

    def delete_recording(self, recording_id: str, *, remove_files: bool = True) -> bool:
        row = self._conn.execute(
            "SELECT file_path, mp4_path FROM recordings WHERE id = ?",
            (str(recording_id),),
        ).fetchone()
        if not row:
            return False
        if remove_files:
            for p_str in (row["file_path"], row["mp4_path"]):
                if p_str:
                    try:
                        p = Path(p_str)
                        if p.is_file():
                            p.unlink()
                    except OSError:
                        pass
        with self._conn:
            cur = self._conn.execute("DELETE FROM recordings WHERE id = ?", (str(recording_id),))
            return cur.rowcount > 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "encrypted": True,
            "dpapi_backed": self.dpapi_backed,
            "tasks": self.list_tasks(limit=25),
            "files": self.list_files(limit=30),
            "recordings": self.list_recordings(limit=25),
        }

"""Long-task structured checkpoints, scratchpad notes, and context handoff for VoxPilot.

Inspired by Skydive's TaskCheckpoint + CheckpointReminder pattern:
- Persists sanitized progress snapshots per task in `<data_dir>/task-checkpoints.json`.
- Redacts typed literals, API keys, and password-like tokens so secrets are NEVER stored.
- Enables seamless continuation when a long multi-step task compacts history or is resumed
  after an interruption/pause without repeating already-completed work.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .memory import _atomic_write_json, _clean_text, sanitize_action_for_memory
from .redact import redact

CHECKPOINTS_FILE = "task-checkpoints.json"
MAX_CHECKPOINTS = 20
MAX_STEPS_PER_CHECKPOINT = 24
MAX_FINDINGS_PER_CHECKPOINT = 12
MAX_NOTES_BYTES = 16 * 1024

_SECRET_HINT_RE = re.compile(
    r"(?:password|passwd|passcode|secret|api[_\s-]?key|access[_\s-]?token|bearer|cvv|pin\s*code|"
    r"密码|口令|密钥|验证码|银行卡)",
    re.I,
)


def sanitize_checkpoint_text(text: str, *, limit: int = 240) -> str:
    """Redact credentials, typed literals, and password-like values before persisting."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    # Redact any `type "..."` or `el_type #N "..."` payloads first.
    cleaned = sanitize_action_for_memory(raw)
    cleaned = redact(cleaned)
    if _SECRET_HINT_RE.search(cleaned):
        # Scrub key=value / key: value style secret assignments while preserving context.
        cleaned = re.sub(
            r"([=:]\s*)([^\s,;，；\"']{4,})",
            r"\1<redacted>",
            cleaned,
        )
    return _clean_text(cleaned, limit=limit)


@dataclass
class TaskCheckpoint:
    task_key: str
    goal: str
    turn: int = 0
    status: str = "active"  # active | paused | handoff
    completed_steps: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    next_steps: str = ""
    notes: dict[str, str] = field(default_factory=dict)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "TaskCheckpoint | None":
        if not isinstance(raw, dict):
            return None
        task_key = str(raw.get("task_key") or "").strip()
        goal = str(raw.get("goal") or "").strip()
        if not task_key or not goal:
            return None
        return cls(
            task_key=task_key[:120],
            goal=goal[:240],
            turn=max(0, int(raw.get("turn") or 0)),
            status=str(raw.get("status") or "active")[:24],
            completed_steps=[str(x) for x in (raw.get("completed_steps") or []) if isinstance(x, str)][
                -MAX_STEPS_PER_CHECKPOINT:
            ],
            findings=[str(x) for x in (raw.get("findings") or []) if isinstance(x, str)][
                -MAX_FINDINGS_PER_CHECKPOINT:
            ],
            next_steps=str(raw.get("next_steps") or "")[:240],
            notes={
                str(k)[:64]: str(v)[:1000]
                for k, v in (raw.get("notes") or {}).items()
                if isinstance(k, str) and isinstance(v, str)
            },
            updated_at=float(raw.get("updated_at") or time.time()),
        )


class TaskCheckpointStore:
    """Atomic, privacy-redacted store of active/paused long-task checkpoints."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._items: dict[str, TaskCheckpoint] = {}
        self._load()

    @classmethod
    def in_data_dir(cls, data_dir: Path | str) -> "TaskCheckpointStore":
        return cls(Path(data_dir) / CHECKPOINTS_FILE)

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        entries = raw.get("checkpoints")
        if not isinstance(entries, dict):
            return
        for key, val in entries.items():
            cp = TaskCheckpoint.from_dict(val)
            if cp is not None:
                self._items[str(key)] = cp

    def _save(self) -> None:
        # Keep only the most recent MAX_CHECKPOINTS entries.
        if len(self._items) > MAX_CHECKPOINTS:
            ordered = sorted(self._items.items(), key=lambda kv: kv[1].updated_at, reverse=True)
            self._items = dict(ordered[:MAX_CHECKPOINTS])
        payload = {
            "version": 1,
            "checkpoints": {k: v.to_dict() for k, v in self._items.items()},
        }
        try:
            _atomic_write_json(self.path, payload)
        except Exception:
            pass

    @staticmethod
    def _cap_notes(notes: dict[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        used = 0
        for k, v in notes.items():
            ck = _clean_text(k, limit=64)
            cv = sanitize_checkpoint_text(v, limit=800)
            if not ck or not cv:
                continue
            size = len(ck.encode("utf-8")) + len(cv.encode("utf-8"))
            if used + size > MAX_NOTES_BYTES:
                break
            out[ck] = cv
            used += size
        return out

    def save_checkpoint(
        self,
        task_key: str,
        *,
        goal: str,
        turn: int,
        completed_steps: list[str] | tuple[str, ...] = (),
        findings: list[str] | tuple[str, ...] = (),
        next_steps: str = "",
        notes: dict[str, str] | None = None,
        status: str = "active",
    ) -> TaskCheckpoint:
        key = _clean_text(task_key, limit=120)
        if not key:
            raise ValueError("empty checkpoint task_key")
        existing = self._items.get(key)
        merged_notes = dict(existing.notes) if existing else {}
        if notes:
            merged_notes.update(notes)
        steps = [
            s
            for raw in completed_steps
            if (s := sanitize_checkpoint_text(raw, limit=180))
        ][-MAX_STEPS_PER_CHECKPOINT:]
        clean_findings = []
        seen_f: set[str] = set()
        for raw in findings:
            f = sanitize_checkpoint_text(raw, limit=200)
            if f and f not in seen_f:
                seen_f.add(f)
                clean_findings.append(f)
        clean_findings = clean_findings[-MAX_FINDINGS_PER_CHECKPOINT:]
        cp = TaskCheckpoint(
            task_key=key,
            goal=sanitize_checkpoint_text(goal, limit=240),
            turn=max(0, int(turn)),
            status=_clean_text(status, limit=24) or "active",
            completed_steps=steps,
            findings=clean_findings,
            next_steps=sanitize_checkpoint_text(next_steps, limit=240),
            notes=self._cap_notes(merged_notes),
            updated_at=time.time(),
        )
        self._items[key] = cp
        self._save()
        return cp

    def append_note(self, task_key: str, note_key: str, value: str) -> TaskCheckpoint | None:
        cp = self._items.get(_clean_text(task_key, limit=120))
        if cp is None:
            return None
        merged = dict(cp.notes)
        merged[note_key] = value
        cp.notes = self._cap_notes(merged)
        cp.updated_at = time.time()
        self._save()
        return cp

    def get_checkpoint(self, task_key: str) -> TaskCheckpoint | None:
        return self._items.get(_clean_text(task_key, limit=120))

    def clear_checkpoint(self, task_key: str) -> bool:
        key = _clean_text(task_key, limit=120)
        if key in self._items:
            del self._items[key]
            self._save()
            return True
        return False

    def format_handoff_context(self, task_key: str, *, max_steps: int = 10) -> str:
        """Render a concise handoff prompt block so a resumed or compacted task never repeats work."""
        cp = self.get_checkpoint(task_key)
        if cp is None:
            return ""
        lines = [
            f"Task Checkpoint Handoff (saved at turn {cp.turn}, status={cp.status}; resume without repeating completed work):",
            f"- Goal: {cp.goal}",
        ]
        if cp.completed_steps:
            recent = cp.completed_steps[-max(1, max_steps):]
            lines.append("- Completed steps: " + "; ".join(recent))
        if cp.findings:
            lines.append("- Key findings/notes: " + " | ".join(cp.findings[-6:]))
        if cp.notes:
            note_pairs = [f"{k}={v}" for k, v in list(cp.notes.items())[:8]]
            lines.append("- Scratchpad: " + "; ".join(note_pairs))
        if cp.next_steps:
            lines.append(f"- Suggested next step: {cp.next_steps}")
        return "\n".join(lines)

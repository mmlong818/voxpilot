"""Local Routine Recorder & 0ms Safe Replay for VoxPilot.

Stores user-saved multi-step command sequences in `<data_dir>/routines.json`.
When a spoken or typed command matches a saved routine trigger, VoxPilot replays
those exact lines locally at 0ms / $0 model cost — while STILL routing every
single command through SafetyGate, App Cage, and the Esc x2 kill switch.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .commands import MUTATING, Rejected, parse_line

MAX_ROUTINES = 60
MAX_STEPS = 25

_POLITE_LEAD = re.compile(
    r"^(?:请(?:帮我)?|帮我|麻烦(?:帮我)?|执行|运行|开始|启动|please\s+|run\s+)+",
    re.I,
)
_PUNCT = re.compile(r"[\s,，。.!！?？;；:：'\"「」『』]+")


def normalize_trigger(text: str) -> str:
    s = (text or "").strip().lower()
    s = _POLITE_LEAD.sub("", s)
    return _PUNCT.sub("", s)


@dataclass
class Routine:
    name: str
    triggers: list[str]
    steps: list[str]
    created_at: float = field(default_factory=time.time)
    run_count: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


class RoutineStore:
    """JSON-backed store of reusable local command routines."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @classmethod
    def in_data_dir(cls, data_dir: Path | str) -> "RoutineStore":
        return cls(Path(data_dir) / "routines.json")

    def _load(self) -> list[Routine]:
        if not self.path.is_file():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        out: list[Routine] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()[:80]
            triggers = [str(t).strip()[:120] for t in (item.get("triggers") or []) if isinstance(t, str) and t.strip()]
            steps = [str(s).strip()[:400] for s in (item.get("steps") or []) if isinstance(s, str) and s.strip()]
            if name and triggers and steps:
                out.append(
                    Routine(
                        name=name,
                        triggers=triggers[:8],
                        steps=steps[:MAX_STEPS],
                        created_at=float(item.get("created_at") or 0.0),
                        run_count=int(item.get("run_count") or 0),
                    )
                )
        return out[:MAX_ROUTINES]

    def _save_all(self, items: list[Routine]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = [r.to_dict() for r in items[:MAX_ROUTINES]]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[dict]:
        return [r.to_dict() for r in self._load()]

    def save(self, name: str, triggers: list[str], steps: list[str]) -> Routine:
        clean_name = (name or "").strip()[:80]
        if not clean_name:
            raise ValueError("routine name is required")
        clean_triggers = [t.strip()[:120] for t in triggers if isinstance(t, str) and t.strip()][:8]
        if not clean_triggers:
            clean_triggers = [clean_name]
        clean_steps: list[str] = []
        for raw_line in steps[:MAX_STEPS]:
            if not isinstance(raw_line, str) or not raw_line.strip():
                continue
            parsed = parse_line(raw_line.strip())
            if parsed is None or isinstance(parsed, Rejected):
                raise ValueError(f"invalid routine step: {raw_line!r}")
            clean_steps.append(parsed.raw)
        if not clean_steps:
            raise ValueError("routine needs at least one valid step")

        items = self._load()
        now = time.time()
        updated = Routine(name=clean_name, triggers=clean_triggers, steps=clean_steps, created_at=now)
        out = [r for r in items if r.name.lower() != clean_name.lower()]
        out.insert(0, updated)
        self._save_all(out)
        return updated

    def delete(self, name: str) -> bool:
        target = (name or "").strip().lower()
        if not target:
            return False
        items = self._load()
        kept = [r for r in items if r.name.lower() != target]
        if len(kept) == len(items):
            return False
        self._save_all(kept)
        return True

    def match(self, user_text: str) -> Routine | None:
        norm = normalize_trigger(user_text)
        if not norm or len(norm) < 2:
            return None
        for routine in self._load():
            for trig in routine.triggers:
                if normalize_trigger(trig) == norm:
                    return routine
            if normalize_trigger(routine.name) == norm:
                return routine
        return None

    def record_run(self, name: str) -> None:
        target = (name or "").strip().lower()
        items = self._load()
        changed = False
        for r in items:
            if r.name.lower() == target:
                r.run_count += 1
                changed = True
                break
        if changed:
            self._save_all(items)


def extract_replayable_steps(confirmed_lines: list[str]) -> list[str]:
    """Keep valid, replayable action steps (open/wait/click/double/type/press/scroll) from a completed run."""
    from .commands import ELEMENT_REF_VERBS

    replayable_verbs = (MUTATING - ELEMENT_REF_VERBS) | {"wait"}
    steps: list[str] = []
    for raw in confirmed_lines:
        line = (raw or "").strip()
        # Strip trailing status notes like " (confirmed by user)"
        if " (" in line and line.endswith(")"):
            candidate = line.rsplit(" (", 1)[0].strip()
        else:
            candidate = line
        parsed = parse_line(candidate)
        if parsed is not None and not isinstance(parsed, Rejected) and parsed.verb in replayable_verbs:
            steps.append(parsed.raw)
    return steps[:MAX_STEPS]

"""Local scheduled / recurring tasks for VoxPilot (`<data_dir>/schedules.json`).

Non-technical friendly schedules (`daily`, `interval`, `weekly`, `once`) that
persist across restarts and execute through the exact same `Session.start()`
pipeline (SafetyGate + App Cage + global Esc x2 + user takeover).
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

MAX_SCHEDULES = 40
MIN_INTERVAL_MIN = 15
MAX_INTERVAL_MIN = 10080  # 7 days
VALID_KINDS = ("daily", "interval", "weekly", "once")
WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
    raw = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp.write_text(raw, encoding="utf-8")
    try:
        for attempt in range(4):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def parse_hhmm(raw: str | None, default: str = "09:00") -> tuple[int, int, str]:
    text = (raw or "").strip()
    m = _HHMM_RE.match(text)
    if not m:
        m = _HHMM_RE.match(default)
        assert m is not None
    hour = max(0, min(23, int(m.group(1))))
    minute = max(0, min(59, int(m.group(2))))
    return hour, minute, f"{hour:02d}:{minute:02d}"


def compute_next_run(
    kind: str,
    *,
    time_hhmm: str = "09:00",
    interval_min: int = 60,
    weekday: int = 0,
    delay_min: int = 0,
    now: float | None = None,
) -> float:
    """Compute the next Unix timestamp for a schedule in the host's local timezone."""
    now_ts = float(now if now is not None else time.time())
    now_dt = datetime.fromtimestamp(now_ts)
    kind = kind if kind in VALID_KINDS else "daily"

    if kind == "interval":
        mins = max(MIN_INTERVAL_MIN, min(MAX_INTERVAL_MIN, int(interval_min or 60)))
        return now_ts + mins * 60.0

    if kind == "once" and int(delay_min or 0) > 0:
        mins = max(1, min(MAX_INTERVAL_MIN, int(delay_min)))
        return now_ts + mins * 60.0

    hour, minute, _ = parse_hhmm(time_hhmm)
    candidate = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)

    if kind in ("daily", "once"):
        if candidate <= now_dt + timedelta(seconds=2):
            candidate += timedelta(days=1)
        return candidate.timestamp()

    # weekly: 0=Mon..6=Sun
    target_wd = max(0, min(6, int(weekday or 0)))
    days_ahead = (target_wd - now_dt.weekday()) % 7
    candidate = candidate + timedelta(days=days_ahead)
    if candidate <= now_dt + timedelta(seconds=2):
        candidate += timedelta(days=7)
    return candidate.timestamp()


def format_schedule_label(job: "ScheduledJob") -> str:
    if job.kind == "daily":
        return f"每天 {job.time_hhmm}"
    if job.kind == "weekly":
        wd = WEEKDAY_CN[max(0, min(6, job.weekday))]
        return f"每{wd} {job.time_hhmm}"
    if job.kind == "interval":
        mins = max(MIN_INTERVAL_MIN, int(job.interval_min or 60))
        if mins % 60 == 0:
            hrs = mins // 60
            return f"每 {hrs} 小时"
        return f"每 {mins} 分钟"
    if job.next_run_at > 0 and job.enabled:
        dt = datetime.fromtimestamp(job.next_run_at)
        return f"单次 {dt.strftime('%H:%M')}"
    return "单次（已完成）"


def format_next_run_text(ts: float, enabled: bool, now: float | None = None) -> str:
    if not enabled or ts <= 0:
        return "已暂停"
    now_dt = datetime.fromtimestamp(float(now if now is not None else time.time()))
    dt = datetime.fromtimestamp(ts)
    if dt.date() == now_dt.date():
        return f"今天 {dt.strftime('%H:%M')}"
    if dt.date() == (now_dt + timedelta(days=1)).date():
        return f"明天 {dt.strftime('%H:%M')}"
    return dt.strftime("%m-%d %H:%M")


@dataclass
class ScheduledJob:
    id: str
    name: str
    command: str
    kind: str = "daily"
    time_hhmm: str = "09:00"
    interval_min: int = 60
    weekday: int = 0
    enabled: bool = True
    next_run_at: float = 0.0
    last_run_at: float = 0.0
    last_status: str = ""
    last_note: str = ""
    run_count: int = 0

    def to_wire(self, now: float | None = None) -> dict[str, Any]:
        d = asdict(self)
        d["schedule_label"] = format_schedule_label(self)
        d["next_run_text"] = format_next_run_text(self.next_run_at, self.enabled, now=now)
        return d

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ScheduledJob":
        kind = str(raw.get("kind") or "daily").strip().lower()
        if kind not in VALID_KINDS:
            kind = "daily"
        _, _, hhmm = parse_hhmm(str(raw.get("time_hhmm") or "09:00"))
        interval_min = max(MIN_INTERVAL_MIN, min(MAX_INTERVAL_MIN, int(raw.get("interval_min") or 60)))
        weekday = max(0, min(6, int(raw.get("weekday") or 0)))
        command = str(raw.get("command") or "").strip()[:400]
        name = str(raw.get("name") or command[:28] or "定时任务").strip()[:60]
        return cls(
            id=str(raw.get("id") or f"sch_{uuid.uuid4().hex[:10]}").strip()[:32],
            name=name,
            command=command,
            kind=kind,
            time_hhmm=hhmm,
            interval_min=interval_min,
            weekday=weekday,
            enabled=bool(raw.get("enabled", True)),
            next_run_at=float(raw.get("next_run_at") or 0.0),
            last_run_at=float(raw.get("last_run_at") or 0.0),
            last_status=str(raw.get("last_status") or "")[:32],
            last_note=str(raw.get("last_note") or "")[:160],
            run_count=max(0, int(raw.get("run_count") or 0)),
        )


class ScheduleStore:
    """Persistent local schedule registry (`<data_dir>/schedules.json`)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> "ScheduleStore":
        return cls(Path(data_dir) / "schedules.json")

    def _load(self) -> list[ScheduledJob]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        items = raw.get("schedules") if isinstance(raw, dict) else []
        if not isinstance(items, list):
            return []
        out: list[ScheduledJob] = []
        for entry in items:
            if isinstance(entry, dict) and str(entry.get("command") or "").strip():
                out.append(ScheduledJob.from_dict(entry))
        return out[:MAX_SCHEDULES]

    def _save_all(self, jobs: list[ScheduledJob]) -> None:
        _atomic_write_json(
            self.path,
            {"version": 1, "schedules": [asdict(j) for j in jobs[:MAX_SCHEDULES]]},
        )

    def list(self, now: float | None = None) -> list[dict[str, Any]]:
        jobs = self._load()
        return [j.to_wire(now=now) for j in jobs]

    def get(self, job_id: str) -> ScheduledJob | None:
        key = (job_id or "").strip()
        if not key:
            return None
        for j in self._load():
            if j.id == key:
                return j
        return None

    def save(self, data: dict[str, Any], now: float | None = None) -> ScheduledJob:
        command = str(data.get("command") or "").strip()[:400]
        if not command:
            raise ValueError("定时任务的执行指令不能为空")
        kind = str(data.get("kind") or "daily").strip().lower()
        if kind not in VALID_KINDS:
            raise ValueError(f"不支持的定时类型：{kind}")
        _, _, hhmm = parse_hhmm(str(data.get("time_hhmm") or "09:00"))
        raw_interval = int(data.get("interval_min") or 60)
        if kind == "interval" and raw_interval < MIN_INTERVAL_MIN:
            raise ValueError(f"间隔定时最少为 {MIN_INTERVAL_MIN} 分钟，防止频繁重复执行")
        interval_min = max(MIN_INTERVAL_MIN, min(MAX_INTERVAL_MIN, raw_interval))
        weekday = max(0, min(6, int(data.get("weekday") or 0)))
        delay_min = max(0, int(data.get("delay_min") or 0))
        enabled = bool(data.get("enabled", True))
        name = str(data.get("name") or "").strip()[:60] or command[:28]

        jobs = self._load()
        existing_id = str(data.get("id") or "").strip()
        existing = next((j for j in jobs if j.id == existing_id), None) if existing_id else None

        next_run = (
            compute_next_run(
                kind,
                time_hhmm=hhmm,
                interval_min=interval_min,
                weekday=weekday,
                delay_min=delay_min,
                now=now,
            )
            if enabled
            else 0.0
        )

        if existing is not None:
            existing.name = name
            existing.command = command
            existing.kind = kind
            existing.time_hhmm = hhmm
            existing.interval_min = interval_min
            existing.weekday = weekday
            existing.enabled = enabled
            existing.next_run_at = next_run
            job = existing
        else:
            if len(jobs) >= MAX_SCHEDULES:
                raise ValueError(f"最多可保存 {MAX_SCHEDULES} 条定时任务，请先删除不需要的任务")
            job = ScheduledJob(
                id=f"sch_{uuid.uuid4().hex[:10]}",
                name=name,
                command=command,
                kind=kind,
                time_hhmm=hhmm,
                interval_min=interval_min,
                weekday=weekday,
                enabled=enabled,
                next_run_at=next_run,
            )
            jobs.append(job)

        self._save_all(jobs)
        return job

    def toggle(self, job_id: str, enabled: bool | None = None, now: float | None = None) -> ScheduledJob | None:
        jobs = self._load()
        target = next((j for j in jobs if j.id == (job_id or "").strip()), None)
        if target is None:
            return None
        next_enabled = (not target.enabled) if enabled is None else bool(enabled)
        target.enabled = next_enabled
        if next_enabled:
            target.next_run_at = compute_next_run(
                target.kind,
                time_hhmm=target.time_hhmm,
                interval_min=target.interval_min,
                weekday=target.weekday,
                now=now,
            )
        else:
            target.next_run_at = 0.0
        self._save_all(jobs)
        return target

    def delete(self, job_id: str) -> bool:
        key = (job_id or "").strip()
        jobs = self._load()
        kept = [j for j in jobs if j.id != key]
        if len(kept) == len(jobs):
            return False
        self._save_all(kept)
        return True

    def due_jobs(self, now: float | None = None) -> list[ScheduledJob]:
        now_ts = float(now if now is not None else time.time())
        return [
            j
            for j in self._load()
            if j.enabled and j.next_run_at > 0 and j.next_run_at <= now_ts
        ]

    def mark_started(self, job_id: str, now: float | None = None, *, manual: bool = False) -> ScheduledJob | None:
        """Advance schedule slot right when starting so a task never double-fires."""
        now_ts = float(now if now is not None else time.time())
        jobs = self._load()
        target = next((j for j in jobs if j.id == (job_id or "").strip()), None)
        if target is None:
            return None
        target.last_run_at = now_ts
        target.last_status = "running"
        target.last_note = "正在执行…"
        target.run_count += 1
        if not manual:
            if target.kind == "once":
                target.enabled = False
                target.next_run_at = 0.0
            else:
                target.next_run_at = compute_next_run(
                    target.kind,
                    time_hhmm=target.time_hhmm,
                    interval_min=target.interval_min,
                    weekday=target.weekday,
                    now=now_ts + 2.0,
                )
        self._save_all(jobs)
        return target

    def mark_finished(
        self,
        job_id: str,
        status: str,
        note: str = "",
        now: float | None = None,
    ) -> ScheduledJob | None:
        jobs = self._load()
        target = next((j for j in jobs if j.id == (job_id or "").strip()), None)
        if target is None:
            return None
        target.last_status = str(status or "ok")[:32]
        target.last_note = str(note or "")[:160]
        if now is not None:
            target.last_run_at = float(now)
        self._save_all(jobs)
        return target

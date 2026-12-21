"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .mapping import Mapping

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}

_WIN_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "记事本": ("notepad.exe",),
    "notepad": ("notepad.exe",),
    "计算器": ("calc.exe", "calculator:"),
    "calculator": ("calc.exe", "calculator:"),
    "calc": ("calc.exe", "calculator:"),
    "画图": ("mspaint.exe",),
    "paint": ("mspaint.exe",),
    "资源管理器": ("explorer.exe",),
    "文件资源管理器": ("explorer.exe",),
    "文件夹": ("explorer.exe",),
    "explorer": ("explorer.exe",),
    "任务管理器": ("taskmgr.exe",),
    "task manager": ("taskmgr.exe",),
    "edge": ("msedge.exe",),
    "microsoft edge": ("msedge.exe",),
    "微软浏览器": ("msedge.exe",),
    "chrome": ("chrome.exe",),
    "google chrome": ("chrome.exe",),
    "谷歌浏览器": ("chrome.exe",),
    "设置": ("ms-settings:",),
    "系统设置": ("ms-settings:",),
    "settings": ("ms-settings:",),
    "照片": ("ms-photos:",),
    "相册": ("ms-photos:",),
    "photos": ("ms-photos:",),
    "微软商店": ("ms-windows-store:",),
    "应用商店": ("ms-windows-store:",),
    "store": ("ms-windows-store:",),
    "日历": ("outlookcal:",),
    "闹钟": ("ms-clock:",),
    "时钟": ("ms-clock:",),
    "截图": ("ms-screenclip:",),
    "终端": ("wt.exe", "powershell.exe"),
    "命令行": ("wt.exe", "cmd.exe"),
}

_WIN_LNK_SYNONYMS: dict[str, tuple[str, ...]] = {
    "微信": ("微信", "wechat", "weixin"),
    "wechat": ("wechat", "微信", "weixin"),
    "企微": ("企业微信", "wxwork"),
    "企业微信": ("企业微信", "wxwork"),
    "qq": ("qq", "腾讯qq"),
    "钉钉": ("钉钉", "dingtalk"),
    "飞书": ("飞书", "feishu", "lark"),
    "网易云音乐": ("网易云音乐", "cloudmusic"),
    "word": ("word", "wps文字"),
    "excel": ("excel", "wps表格"),
    "ppt": ("powerpoint", "wps演示"),
    "wps": ("wps",),
}


def _open_windows_app(name: str) -> str | None:
    """Launch a Windows app via the startup AppCatalog mirror (Registry, Start Menu, UWP Store, URIs).

    Returns None on success, or an error string when not found.
    """
    target = (name or "").strip()
    if not target:
        return "open_not_found: empty app name"

    from ..safety.sandbox import CLEAN_BROWSER_ALIASES, launch_clean_browser

    if target.lower() in CLEAN_BROWSER_ALIASES:
        _kind, err = launch_clean_browser()
        return err

    from ..memory import get_memory_hub

    hub = None
    try:
        hub = get_memory_hub()
    except Exception:
        hub = None

    from ..instant import safe_open_url

    safe_url = safe_open_url(target)
    if safe_url is not None:
        try:
            os.startfile(safe_url)  # type: ignore[attr-defined]
            if hub is not None:
                try:
                    hub.habits.record_site_use("", safe_url, spoken_query=target)
                except Exception:
                    pass
            return None
        except Exception as exc:
            return f"open_failed: {type(exc).__name__}: {exc}"

    from ..app_catalog import get_app_catalog

    catalog = get_app_catalog()
    habit_store = hub.habits if hub is not None else None
    err, entry = catalog.launch_resolved(target, habit_store=habit_store)
    if err is None:
        if hub is not None and entry is not None:
            try:
                hub.habits.record_app_use(entry.name, spoken_query=target, target_path=entry.target)
            except Exception:
                pass
        return None

    # On cache miss: if catalog schema is outdated or hasn't scanned in the last 30s, do ONE fresh scan and retry!
    if err.startswith("open_not_found:") and (
        catalog.needs_schema_upgrade() or (time.time() - catalog.refreshed_at() >= 30.0)
    ):
        try:
            catalog.refresh_sync()
            err, entry = catalog.launch_resolved(target, habit_store=habit_store)
            if err is None:
                if hub is not None and entry is not None:
                    try:
                        hub.habits.record_app_use(entry.name, spoken_query=target, target_path=entry.target)
                    except Exception:
                        pass
                return None
        except Exception:
            pass

    key = target.lower()

    # Fallback: known built-in Windows aliases and Store URIs.
    for candidate in _WIN_APP_ALIASES.get(key, ()):
        if candidate.endswith(":"):
            os.startfile(candidate)  # type: ignore[attr-defined]
            if hub is not None:
                try:
                    hub.habits.record_app_use(target, target_path=candidate)
                except Exception:
                    pass
            return None
        resolved = shutil.which(candidate)
        if resolved:
            subprocess.Popen([resolved])
            if hub is not None:
                try:
                    hub.habits.record_app_use(target, target_path=resolved)
                except Exception:
                    pass
            return None
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            for sub in (
                Path(base) / "Microsoft" / "Edge" / "Application" / candidate,
                Path(base) / "Google" / "Chrome" / "Application" / candidate,
            ):
                if sub.is_file():
                    subprocess.Popen([str(sub)], cwd=str(sub.parent))
                    if hub is not None:
                        try:
                            hub.habits.record_app_use(target, target_path=str(sub))
                        except Exception:
                            pass
                    return None

    # Final fallback: if an app matching `target` is already running (even minimized), restore & focus it!
    try:
        from .win_apps import focus_running_windows_app

        focused, disp = focus_running_windows_app(target, catalog=catalog, habit_store=habit_store)
        if focused:
            if hub is not None and disp:
                try:
                    hub.habits.record_app_use(disp, spoken_query=target)
                except Exception:
                    pass
            return None
    except Exception:
        pass

    return err


def _close_windows_app(target: str, *, force_tray: bool = False) -> tuple[str | None, str]:
    from ..app_catalog import get_app_catalog
    from ..memory import get_memory_hub
    from .win_apps import close_windows_target

    hub = None
    try:
        hub = get_memory_hub()
    except Exception:
        hub = None
    catalog = get_app_catalog()
    return close_windows_target(
        target,
        force_tray=force_tray,
        catalog=catalog,
        habit_store=hub.habits if hub is not None else None,
    )


@dataclass
class ExecResult:
    command: Command
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None  # session time the last OS event was posted
    injected: bool = False
    error: str | None = None
    note: str = ""


class Executor:
    def __init__(self, backend, clock: SessionClock, killswitch: KillSwitch | None = None, live: bool = False):
        self.backend = backend
        self.clock = clock
        self.killswitch = killswitch or KillSwitch()
        self.live = live
        self.held = HeldState()
        if hasattr(backend, "set_stop_check"):
            backend.set_stop_check(lambda: self.killswitch.stopped)

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb in ELEMENT_VERBS:
            # Only a client that sent the element table can act on its ids.
            res.error = "element commands need a client with an element table"
            return res
        if cmd.verb == "open" and self.live:
            if sys.platform == "win32":
                target = str(cmd.args.get("text") or cmd.args.get("name") or "")
                err = _open_windows_app(target)
                if err is not None:
                    res.error = err
                else:
                    res.posted_t = self.clock.now()
                    res.injected = True
                return res
            # Opening apps and folders on macOS is done by the Freefall app client.
            res.error = "open needs the Freefall app client"
            return res
        if cmd.verb == "close" and self.live:
            if sys.platform == "win32":
                target = str(cmd.args.get("text") or "window")
                force_tray = bool(cmd.args.get("force"))
                err, summary = _close_windows_app(target, force_tray=force_tray)
                if err is not None:
                    res.error = err
                else:
                    res.posted_t = self.clock.now()
                    res.injected = True
                    res.note = summary
                return res
            res.error = "close needs Windows host execution"
            return res
        if cmd.verb not in INPUT_VERBS:
            res.posted_t = self.clock.now()
            return res
        if cmd.verb == "type" and any(k in self.held.keys for k in ("control", "cmd", "rightcontrol", "rightcmd")):
            res.error = "refused: cannot type while control or cmd is held"
            return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            res.events = plan_events(cmd, mapping, deepcopy(self.held))
        except Exception as exc:
            res.error = str(exc)
            return res
        try:
            await self._post_events(res)
        except BaseException:
            self.release_all()
            raise
        if res.error:
            self.release_all()
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        return res

    async def _post_events(self, res: ExecResult) -> None:
        prev: OSEvent | None = None
        for ev in res.events:
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                await asyncio.sleep(ev.ms / 1000.0)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                await asyncio.sleep(0.015)  # let the target see hover before the press
            elif self.live and prev is not None and prev.kind == "mouse_down" and ev.kind == "mouse_up":
                await asyncio.sleep(0.025)  # realistic click hold so Chromium/web links never drop 0ms clicks
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            self.backend.post(ev)
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
            elif ev.kind == "mouse_up":
                self.held.button = None
            prev = ev

    def release_all(self) -> list[OSEvent]:
        evs = release_all(self.held)
        for ev in evs:
            try:
                self.backend.post(ev)
            except Exception:
                pass
        return evs

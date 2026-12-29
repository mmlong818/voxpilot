"""Fast, safe Windows window closing & tray/background app quitting.

Distinguishes the two real-world Windows cases cleanly:
1. Current expanded page / window:
   - `tab` / `page`: restores focus off VoxPilot's floating pill and sends `Ctrl+W` (< 50 ms).
   - `window`: sends `WM_CLOSE` directly to the active non-VoxPilot window (< 50 ms).
2. Named app & background / bottom-right system-tray resident apps (e.g. WeChat, QQ, 99U):
   - Graceful close (`force_tray=False`): if the app has visible expanded window(s),
     sends `WM_CLOSE` immediately; if it has NO visible window (already minimized to the
     bottom-right tray / background) and its process is running, cleanly exits the
     tray-resident process.
   - Full / tray quit (`force_tray=True`, e.g. "彻底退出微信" / "把右下角的99游关掉"):
     sends `WM_CLOSE` to any visible window first (short grace period to save state),
     then cleanly terminates the remaining tray/background process tree via `taskkill`.

Critical Windows OS processes and VoxPilot itself are strictly protected and can NEVER be killed.
"""
from __future__ import annotations

import csv
import ctypes
import io
import os
import subprocess
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..fuzzy_match import fuzzy_score, normalize_entity, phonetic_fold

CREATE_NO_WINDOW = 0x08000000
WM_CLOSE = 0x0010
SW_RESTORE = 9

# Critical Windows OS daemons & VoxPilot itself — NEVER allow killing or force-closing these.
PROTECTED_SYSTEM_PROCESSES: frozenset[str] = frozenset(
    {
        "system",
        "registry",
        "smss",
        "csrss",
        "wininit",
        "winlogon",
        "lsass",
        "services",
        "svchost",
        "dwm",
        "explorer",
        "sihost",
        "ctfmon",
        "conhost",
        "taskmgr",
        "searchhost",
        "searchapp",
        "startmenuexperiencehost",
        "shellexperiencehost",
        "textinputhost",
        "runtimebroker",
        "audiodg",
        "fontdrvhost",
        "lsaiso",
        "memory compression",
        "msmpeng",
        "securityhealthservice",
        "voxpilot",
        "voxpilot-brain",
        "voxpilot-desktop",
        "freefall",
        "freefall-windows",
    }
)


def _exe_stem(name: str) -> str:
    s = (name or "").strip().strip('"').lower()
    if "\\" in s or "/" in s:
        s = Path(s).name.lower()
    return s.removesuffix(".exe")


def is_protected_process(name: str) -> bool:
    """Return True if `name` refers to a protected Windows system process or VoxPilot itself."""
    stem = _exe_stem(name)
    if not stem:
        return True
    if stem in PROTECTED_SYSTEM_PROCESSES:
        return True
    if stem.startswith(("voxpilot", "freefall")):
        return True
    return False


@dataclass(frozen=True)
class RunningWindow:
    hwnd: int
    pid: int
    exe_name: str  # e.g. "WeChat.exe"
    title: str
    visible: bool
    iconic: bool = False

    @property
    def stem(self) -> str:
        return _exe_stem(self.exe_name)


@dataclass(frozen=True)
class RunningProcess:
    pid: int
    exe_name: str  # e.g. "WeChat.exe"

    @property
    def stem(self) -> str:
        return _exe_stem(self.exe_name)


def list_windows_top_windows() -> list[RunningWindow]:
    """Enumerate visible top-level non-VoxPilot Windows windows with PID & exe name."""
    if sys.platform != "win32":
        return []
    out: list[RunningWindow] = []
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        pid_cache: dict[int, str] = {}
        my_pid = os.getpid()

        def _proc_exe(pid_val: int) -> str:
            if pid_val in pid_cache:
                return pid_cache[pid_val]
            exe = ""
            h = kernel32.OpenProcess(0x1000, False, pid_val)
            if h:
                try:
                    sz = wintypes.DWORD(1024)
                    buf = ctypes.create_unicode_buffer(sz.value)
                    if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                        exe = Path(buf.value).name
                finally:
                    kernel32.CloseHandle(h)
            pid_cache[pid_val] = exe
            return exe

        def _cb(hwnd, _lparam) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                iconic = bool(user32.IsIconic(hwnd))
                if not iconic:
                    rc = wintypes.RECT()
                    if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                        if (int(rc.right) - int(rc.left)) < 24 or (int(rc.bottom) - int(rc.top)) < 24:
                            return True
                n = int(user32.GetWindowTextLengthW(hwnd))
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value.strip()
                if not title:
                    return True
                low_t = title.lower()
                if low_t.startswith("voxpilot") or low_t in {"program manager", "windows input experience"}:
                    return True
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == my_pid:
                    return True
                exe = _proc_exe(int(pid.value))
                if exe.lower().startswith(("voxpilot", "freefall")):
                    return True
                out.append(
                    RunningWindow(
                        hwnd=int(hwnd),
                        pid=int(pid.value),
                        exe_name=exe,
                        title=title[:160],
                        visible=True,
                        iconic=iconic,
                    )
                )
            except Exception:
                pass
            return True

        cb_ref = WNDENUMPROC(_cb)
        user32.EnumWindows(cb_ref, 0)
    except Exception:
        return []
    return out


def list_windows_processes() -> list[RunningProcess]:
    """Enumerate currently running Windows processes (including background / tray-only apps)."""
    if sys.platform != "win32":
        return []
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        if proc.returncode != 0 or not proc.stdout:
            return []
        my_pid = os.getpid()
        out: list[RunningProcess] = []
        for row in csv.reader(io.StringIO(proc.stdout)):
            if len(row) < 2:
                continue
            exe = row[0].strip()
            try:
                pid = int(row[1].strip())
            except ValueError:
                continue
            if not exe or pid == my_pid:
                continue
            out.append(RunningProcess(pid=pid, exe_name=exe))
        return out
    except Exception:
        return []


WM_SYSCOMMAND = 0x0112
SC_CLOSE = 0xF060


def _post_wm_close_win32(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
    except Exception:
        return False


def _post_sc_close_win32(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        return bool(user32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_CLOSE, 0))
    except Exception:
        return False


def _is_window_visible_win32(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        return bool(user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd))
    except Exception:
        return False


def _send_ctrl_w_to_underlying_win32() -> bool:
    if sys.platform != "win32":
        return False
    try:
        from .events import OSEvent
        from .win32 import Win32Backend, foreground_window_snapshot

        info = foreground_window_snapshot()
        if info and info.get("hwnd") and not info.get("is_self"):
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.restype = wintypes.BOOL
            user32.SetForegroundWindow(int(info["hwnd"]))
            time.sleep(0.025)
        backend = Win32Backend()
        for ev in (
            OSEvent("key_down", key="control"),
            OSEvent("key_down", key="w"),
            OSEvent("key_up", key="w"),
            OSEvent("key_up", key="control"),
        ):
            backend.post(ev)
        return True
    except Exception:
        return False


def _taskkill_image_win32(exe_name: str, *, force: bool = True) -> bool:
    if sys.platform != "win32" or not exe_name or is_protected_process(exe_name):
        return False
    img = Path(exe_name).name
    if not img.lower().endswith(".exe"):
        img = img + ".exe"
    cmd = ["taskkill", "/IM", img, "/T"]
    if force:
        cmd.append("/F")
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _extract_candidate_stems_and_names(
    target: str,
    *,
    catalog: Any = None,
    habit_store: Any = None,
) -> tuple[str, set[str], list[str]]:
    """Resolve spoken `target` into (display_name, candidate_exe_stems, match_phrases)."""
    display = target.strip()
    stems: set[str] = set()
    phrases: list[str] = [display]

    # Common well-known Chinese app -> Windows exe stem hints (helps even before catalog scan).
    builtin_stems: dict[str, tuple[str, ...]] = {
        "微信": ("wechat", "weixin"),
        "wechat": ("wechat", "weixin"),
        "企业微信": ("wxwork",),
        "企微": ("wxwork",),
        "qq": ("qq", "qqsc"),
        "钉钉": ("dingtalk",),
        "飞书": ("feishu", "lark"),
        "网龙99u": ("99u", "nd99u", "99uclient"),
        "网龙99游": ("99u", "nd99u", "99uclient"),
        "99u": ("99u", "nd99u", "99uclient"),
        "99游": ("99u", "nd99u", "99uclient"),
        "网易云音乐": ("cloudmusic",),
        "网易云": ("cloudmusic",),
        "qq音乐": ("qqmusic",),
        "记事本": ("notepad",),
        "计算器": ("calculatorapp", "calculator", "calc"),
        "画图": ("mspaint",),
        "浏览器": ("msedge", "chrome", "firefox", "brave", "360se", "360chrome", "qqbrowser"),
        "edge": ("msedge",),
        "微软浏览器": ("msedge",),
        "chrome": ("chrome",),
        "谷歌浏览器": ("chrome",),
        "谷歌": ("chrome",),
        "火狐": ("firefox",),
        "火狐浏览器": ("firefox",),
        "百度网盘": ("baidunetdisk",),
        "迅雷": ("thunder",),
        "wps": ("wps", "et", "wpp"),
    }
    nt = normalize_entity(display)
    pt = phonetic_fold(display)
    for k, vals in builtin_stems.items():
        if nt == normalize_entity(k) or pt == phonetic_fold(k):
            stems.update(vals)

    if catalog is not None:
        try:
            ent = catalog.resolve(display, habit_store=habit_store)
            if ent is not None:
                display = ent.name
                phrases.append(ent.name)
                phrases.extend(ent.aliases)
                if ent.kind == "exe" and ent.target:
                    stems.add(_exe_stem(ent.target))
                elif ent.kind == "lnk" and ent.target:
                    stems.add(_exe_stem(Path(ent.target).stem))
                for al in ent.aliases:
                    if al.isascii() and len(al) >= 2:
                        stems.add(_exe_stem(al))
        except Exception:
            pass
    elif habit_store is not None:
        try:
            aliased = habit_store.lookup_app_alias(display)
            if aliased:
                display = aliased
                phrases.append(aliased)
        except Exception:
            pass

    if display.isascii():
        stems.add(_exe_stem(display))
    stems.discard("")
    return display, stems, list(dict.fromkeys(p for p in phrases if p))


def match_running_windows_and_processes(
    target: str,
    windows: list[RunningWindow],
    processes: list[RunningProcess],
    *,
    catalog: Any = None,
    habit_store: Any = None,
) -> tuple[str, list[RunningWindow], list[str]]:
    """Match a spoken app name against live visible windows and running processes (including tray-only)."""
    display, stems, phrases = _extract_candidate_stems_and_names(
        target, catalog=catalog, habit_store=habit_store
    )

    matched_wins: list[RunningWindow] = []
    matched_exes: dict[str, str] = {}  # stem -> canonical "Foo.exe"

    for win in windows:
        if is_protected_process(win.exe_name):
            continue
        hit = False
        if win.stem and win.stem in stems:
            hit = True
        else:
            for p in phrases:
                if win.stem and fuzzy_score(p, win.stem) >= 0.80:
                    hit = True
                    break
                if win.title and fuzzy_score(p, win.title) >= 0.78:
                    hit = True
                    break
        if hit:
            matched_wins.append(win)
            if win.stem and win.exe_name:
                matched_exes[win.stem] = win.exe_name

    for proc in processes:
        if is_protected_process(proc.exe_name):
            continue
        if proc.stem in matched_exes:
            continue
        if proc.stem in stems:
            matched_exes[proc.stem] = proc.exe_name
            continue
        for p in phrases:
            if fuzzy_score(p, proc.stem) >= 0.84:
                matched_exes[proc.stem] = proc.exe_name
                break

    return display, matched_wins, list(matched_exes.values())


def focus_running_windows_app(
    target: str,
    *,
    catalog: Any = None,
    habit_store: Any = None,
) -> tuple[bool, str]:
    """If an app matching `target` already has a visible/minimized window, restore & focus it."""
    if sys.platform != "win32":
        return False, ""
    wins = list_windows_top_windows()
    display, matched_wins, _exes = match_running_windows_and_processes(
        target, wins, [], catalog=catalog, habit_store=habit_store
    )
    if not matched_wins:
        return False, ""
    win = matched_wins[0]
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        if win.iconic:
            user32.ShowWindow(win.hwnd, SW_RESTORE)
        user32.SetForegroundWindow(win.hwnd)
        return True, display
    except Exception:
        return False, ""


def close_windows_target(
    target: str,
    *,
    force_tray: bool = False,
    catalog: Any = None,
    habit_store: Any = None,
    window_lister: Callable[[], list[RunningWindow]] | None = None,
    process_lister: Callable[[], list[RunningProcess]] | None = None,
    wm_closer: Callable[[int], bool] | None = None,
    sc_closer: Callable[[int], bool] | None = None,
    window_alive_checker: Callable[[int], bool] | None = None,
    tab_closer: Callable[[], bool] | None = None,
    process_killer: Callable[[str, bool], bool] | None = None,
    fg_provider: Callable[[], dict[str, Any] | None] | None = None,
    grace_s: float = 0.25,
) -> tuple[str | None, str]:
    """Close a tab, foreground window, or named/tray-resident Windows app immediately.

    Returns ``(error_or_None, chinese_summary)``.
    """
    raw = (target or "window").strip()
    low = raw.lower()

    _close_tab = tab_closer or _send_ctrl_w_to_underlying_win32
    _post_close = wm_closer or _post_wm_close_win32
    _post_sc_close = sc_closer or _post_sc_close_win32
    _is_alive = window_alive_checker or _is_window_visible_win32
    _list_wins = window_lister or list_windows_top_windows
    _list_procs = process_lister or list_windows_processes
    _kill_img = process_killer or (lambda exe, f: _taskkill_image_win32(exe, force=f))
    if fg_provider is None:
        from .win32 import foreground_window_snapshot

        _fg_info = foreground_window_snapshot
    else:
        _fg_info = fg_provider

    # 1. Close current browser tab / page ("关闭页面" / "退出页面" / "关闭标签页")
    if low in {"tab", "page", "页面", "网页", "标签", "标签页"}:
        if _close_tab():
            return None, "已关闭当前页面"
        return "close_failed: 无法向当前页面发送关闭指令", ""

    # 2. Close current active expanded window ("关闭" / "退出" / "关闭窗口")
    if low in {"window", "current", "当前", "窗口", "当前窗口", "当前软件"}:
        info = _fg_info()
        if not info or info.get("is_self") or not info.get("hwnd"):
            return "close_not_found: 当前没有可关闭的前台窗口", ""
        app_name = str(info.get("app") or info.get("title") or "当前窗口")
        hwnd = int(info["hwnd"])
        if force_tray and is_protected_process(app_name):
            return f"protected_process: 为保护系统稳定，禁止彻底结束系统进程「{app_name}」", ""
        _post_close(hwnd)
        if force_tray and app_name:
            if grace_s > 0:
                time.sleep(grace_s)
            exe = app_name if app_name.lower().endswith(".exe") else f"{app_name}.exe"
            _kill_img(exe, True)
            return None, f"已彻底退出「{app_name}」（含后台/托盘驻留）"
        return None, f"已关闭「{app_name}」窗口"

    # 3. Named application (visible window OR background / bottom-right tray resident!)
    if is_protected_process(raw):
        return f"protected_process: 为保护系统稳定，禁止关闭系统进程或 VoxPilot 自身（{raw}）", ""

    wins = _list_wins()
    procs = _list_procs()
    display, matched_wins, matched_exes = match_running_windows_and_processes(
        raw, wins, procs, catalog=catalog, habit_store=habit_store
    )
    if is_protected_process(display):
        return f"protected_process: 为保护系统稳定，禁止关闭系统进程（{display}）", ""

    if not matched_wins and not matched_exes:
        return f"close_not_running: 未发现正在运行或后台驻留的「{display}」", ""

    # Case A: User asked for full/tray quit ("彻底退出XXX" / "关掉右下角的XXX" / "关掉后台的XXX")
    if force_tray:
        for w in matched_wins:
            _post_close(w.hwnd)
        if matched_wins and grace_s > 0:
            time.sleep(grace_s)
        killed_any = False
        for exe in matched_exes:
            if _kill_img(exe, True):
                killed_any = True
        if killed_any or matched_wins:
            return None, f"已彻底退出「{display}」（含后台/右下角托盘驻留）"
        return f"close_failed: 无法退出「{display}」（可能需要管理员权限）", ""

    # Case B: Normal named close ("关闭微信" / "关闭网易云音乐" / "退出网龙99游"):
    # - If visible expanded window exists -> send WM_CLOSE, verify it actually closed;
    #   if stubborn CEF/Electron apps (e.g. NetEase Cloud Music) ignore WM_CLOSE, retry
    #   WM_SYSCOMMAND/SC_CLOSE and escalate cleanly to taskkill so we never falsely report closed!
    # - If NO visible window exists (already minimized to bottom-right tray/background!) -> quit the tray process!
    if matched_wins:
        for w in matched_wins:
            _post_close(w.hwnd)
        if grace_s > 0:
            time.sleep(grace_s)
        still_open = [w for w in matched_wins if _is_alive(w.hwnd)]
        if not still_open:
            return None, f"已关闭「{display}」窗口"
        # Retry with SC_CLOSE (mimics clicking the window's native 'X' button)
        for w in still_open:
            _post_sc_close(w.hwnd)
        if grace_s > 0:
            time.sleep(min(grace_s, 0.2))
        still_open = [w for w in still_open if _is_alive(w.hwnd)]
        if not still_open:
            return None, f"已关闭「{display}」窗口"
        # Stubborn app still visible after WM_CLOSE + SC_CLOSE: cleanly terminate its process tree.
        killed_any = False
        for exe in matched_exes:
            if _kill_img(exe, False) or _kill_img(exe, True):
                killed_any = True
        if killed_any:
            return None, f"已关闭「{display}」（窗口未响应常规关闭，已安全结束进程）"
        return f"close_failed: 「{display}」窗口未响应关闭指令（可能需要管理员权限）", ""

    killed_any = False
    for exe in matched_exes:
        if _kill_img(exe, True):
            killed_any = True
    if killed_any:
        return None, f"检测到「{display}」正在后台/右下角托盘驻留，已彻底退出"
    return f"close_failed: 无法关闭后台驻留的「{display}」（可能需要管理员权限）", ""

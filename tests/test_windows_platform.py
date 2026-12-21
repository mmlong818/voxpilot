"""Comprehensive offline tests for Stage 1 Python Windows platform adaptation.

Runs on every OS (Linux, macOS, Windows) without touching real Win32 APIs,
the desktop, hardware input, or the network.
"""
from __future__ import annotations

import asyncio
import ctypes
import threading
import tomllib
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

import pytest

from freefall import _win32, act, cli, instant
from freefall.act import ax, backend, interrupt, interrupt_win, keys, win32, windows
from freefall.act.events import HeldState, OSEvent, plan_events
from freefall.brain import prompt
from freefall.capture import backends, displays, displays_win
from freefall.commands import Command, parse_line
from freefall.config import Config
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame


def _signed32(value: int) -> int:
    return value - (1 << 32) if value >= (1 << 31) else value


# ------------------------------------------------ DPI awareness & multi-display
def test_enable_dpi_awareness_v2_v1_already_and_error():
    calls = []

    u_v2 = SimpleNamespace(
        SetProcessDpiAwarenessContext=lambda ctx: calls.append(("v2", ctx.value)) or True
    )
    assert _win32.enable_dpi_awareness(user32=u_v2, shcore=SimpleNamespace()) == "per_monitor_v2"
    assert calls[-1][0] == "v2"

    u_no_v2 = SimpleNamespace(SetProcessDpiAwarenessContext=lambda _ctx: False)
    sh_v1 = SimpleNamespace(SetProcessDpiAwareness=lambda mode: 0 if mode == 2 else 1)
    assert _win32.enable_dpi_awareness(user32=u_no_v2, shcore=sh_v1) == "per_monitor_v1"

    def get_already(_proc, out_ptr):
        ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_int))[0] = _win32.PROCESS_PER_MONITOR_DPI_AWARE
        return 0

    sh_already = SimpleNamespace(
        SetProcessDpiAwareness=lambda _mode: -2147024891,  # E_ACCESSDENIED
        GetProcessDpiAwareness=get_already,
    )
    assert _win32.enable_dpi_awareness(user32=u_no_v2, shcore=sh_already) == "already_per_monitor"

    def get_unaware(_proc, out_ptr):
        ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_int))[0] = 0
        return 0

    sh_fail = SimpleNamespace(
        SetProcessDpiAwareness=lambda _mode: -2147024891,
        GetProcessDpiAwareness=get_unaware,
    )
    with pytest.raises(RuntimeError, match="Per-monitor DPI awareness unavailable"):
        _win32.enable_dpi_awareness(user32=u_no_v2, shcore=sh_fail)


def test_win32_multi_monitor_enumeration_and_cursor(monkeypatch):
    monkeypatch.setattr(displays_win, "ensure_dpi_aware", lambda: None)

    monitors = {
        101: (r"\\.\DISPLAY2", (-1920, -100, 0, 980), 0),
        102: (r"\\.\DISPLAY1", (0, 0, 2560, 1440), displays_win.MONITORINFOF_PRIMARY),
        103: (r"\\.\DISPLAY3", (2560, 0, 4480, 1080), 0),
    }

    def enum_monitors(_hdc, _clip, callback, lparam):
        for hm in monitors:
            if not callback(hm, None, None, lparam):
                break
        return True

    def get_monitor_info(hm, ptr):
        name, (left, top, right, bottom), flags = monitors[hm]
        info = ctypes.cast(ptr, ctypes.POINTER(displays_win._MONITORINFOEXW)).contents
        info.rcMonitor = wintypes.RECT(left, top, right, bottom)
        info.dwFlags = flags
        info.szDevice = name
        return True

    def get_cursor_pos(ptr):
        pt = ctypes.cast(ptr, ctypes.POINTER(wintypes.POINT)).contents
        pt.x, pt.y = -400, 250
        return True

    fake_user32 = SimpleNamespace(
        EnumDisplayMonitors=enum_monitors,
        GetMonitorInfoW=get_monitor_info,
        GetCursorPos=get_cursor_pos,
    )

    found = displays_win.list_displays(user32=fake_user32)
    assert [d.display_id for d in found] == [1, 2, 3]
    assert found[0].is_main and (found[0].x, found[0].y, found[0].width_pt, found[0].height_pt) == (0, 0, 2560, 1440)
    assert not found[1].is_main and (found[1].x, found[1].y, found[1].width_pt, found[1].height_pt) == (-1920, -100, 1920, 1080)
    assert all(d.scale == 1.0 for d in found)
    assert displays_win.cursor_position(user32=fake_user32) == (-400.0, 250.0)

    # Verify capture/displays.py platform dispatch + pick_display under negative-origin cursor.
    monkeypatch.setattr(displays, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(displays_win, "_get_user32", lambda: fake_user32)
    assert displays.pick_display(0).display_id == 2
    assert displays.pick_display(1).display_id == 1
    assert displays.pick_display(3).display_id == 3


def test_query_monitor_dpi_scale_and_mss_backend_enables_dpi(monkeypatch):
    def get_dpi(_hm, _dpi_type, dx_ptr, dy_ptr):
        ctypes.cast(dx_ptr, ctypes.POINTER(wintypes.UINT))[0] = 144  # 150%
        ctypes.cast(dy_ptr, ctypes.POINTER(wintypes.UINT))[0] = 144
        return 0

    fake_shcore = SimpleNamespace(GetDpiForMonitor=get_dpi)
    assert displays_win.query_monitor_dpi_scale(101, shcore=fake_shcore) == 1.5
    assert displays_win.query_monitor_dpi_scale(101, shcore=SimpleNamespace()) == 1.0

    dpi_called = []
    monkeypatch.setattr(backends, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(_win32, "ensure_dpi_aware", lambda: dpi_called.append(True))
    be = backends.make_backend("auto")
    assert isinstance(be, backends.MSSBackend)
    assert dpi_called == [True]
    with pytest.raises(backends.CaptureError, match="macOS-only"):
        backends.make_backend("sck")


# -------------------------------------------- Win32 SendInput + VK_* + act API
def test_act_exports_and_win_vk_codes(monkeypatch):
    assert act.OUR_TAG == _win32.OUR_TAG == win32.OUR_TAG == 0x05C7D1FE
    assert act.Win32Backend is win32.Win32Backend is windows.WindowsBackend
    assert keys.WIN_VK_CODES["a"] == 0x41
    assert keys.WIN_VK_CODES["0"] == 0x30
    assert keys.WIN_VK_CODES["return"] == 0x0D
    assert keys.WIN_VK_CODES["escape"] == 0x1B
    assert keys.WIN_VK_CODES["delete"] == 0x08
    assert keys.WIN_VK_CODES["forwarddelete"] == 0x2E
    assert keys.WIN_VK_CODES["cmd"] == 0x5B
    assert keys.WIN_VK_CODES["control"] == 0xA2
    assert keys.WIN_VK_CODES["option"] == 0xA4
    assert keys.WIN_VK_CODES["insert"] == 0x2D
    assert keys.WIN_VK_CODES["printscreen"] == 0x2C
    assert keys.win_vk_for("win") == 0x5B
    assert keys.win_vk_for("ctrl") == 0xA2
    assert keys.win_vk_for("alt") == 0xA4
    assert keys.win_vk_for("rctrl") == 0xA3
    assert keys.is_win_extended(0x25)  # VK_LEFT
    assert keys.is_win_extended(0x5B)  # VK_LWIN
    assert not keys.is_win_extended(0x41)  # 'A'

    # Platform backend factory chooses Win32Backend on win32 in live mode.
    monkeypatch.setattr(backend, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(_win32, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(win32, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(
        ctypes,
        "WinDLL",
        lambda name, **kw: SimpleNamespace(SendInput=lambda *a: 0),
        raising=False,
    )
    assert isinstance(act.make_input_backend(False), act.DryRunBackend)
    assert isinstance(act.make_input_backend(True), win32.Win32Backend)


def test_win32_sendinput_backend_full_event_coverage(monkeypatch):
    monkeypatch.setattr(win32, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(win32, "time", SimpleNamespace(sleep=lambda _s: None))

    sent_batches: list[list[win32.INPUT]] = []
    fake_user32 = SimpleNamespace(
        GetSystemMetrics=lambda metric: {
            win32.SM_XVIRTUALSCREEN: -1920,
            win32.SM_YVIRTUALSCREEN: 0,
            win32.SM_CXVIRTUALSCREEN: 3840,
            win32.SM_CYVIRTUALSCREEN: 1080,
        }[metric],
        MapVirtualKeyW=lambda vk, _mode: 0x1E,
        SendInput=lambda count, arr, size: (
            sent_batches.append([arr[i] for i in range(count)]) or count
        ),
    )

    be = win32.Win32Backend(user32=fake_user32)

    # Mouse move on negative-origin secondary monitor
    be.post(OSEvent("mouse_move", -1920, 0))
    inp = sent_batches[-1][0]
    assert inp.type == win32.INPUT_MOUSE
    assert inp.mi.dx == 0 and inp.mi.dy == 0
    assert inp.mi.dwExtraInfo == _win32.OUR_TAG

    # Right click & scroll clamping
    be.post(OSEvent("mouse_down", 0, 540, button="right"))
    assert sent_batches[-1][-1].mi.dwFlags == win32.MOUSEEVENTF_RIGHTDOWN
    be.post(OSEvent("scroll", 0, 540, dx=3, dy=-1000))  # 3 lines = 1 notch (120); dy=-1000 clamped to MIN_WHEEL_DATA
    wheels = [i for i in sent_batches[-1] if i.mi.dwFlags in {win32.MOUSEEVENTF_WHEEL, win32.MOUSEEVENTF_HWHEEL}]
    assert _signed32(wheels[0].mi.mouseData) == win32.MIN_WHEEL_DATA
    assert _signed32(wheels[1].mi.mouseData) == -120

    # Key down/up with extended flag and OUR_TAG
    be.post(OSEvent("key_down", keycode=123, key="left"))
    k_inp = sent_batches[-1][0]
    assert k_inp.ki.wVk == 0x25 and (k_inp.ki.dwFlags & win32.KEYEVENTF_EXTENDEDKEY)
    assert k_inp.ki.dwExtraInfo == _win32.OUR_TAG

    # Unicode Chinese + emoji surrogate pair (sent per-character so Esc can stop mid-string)
    before = len(sent_batches)
    be.post(OSEvent("unicode", text="你好😀"))
    u_batches = sent_batches[before:]
    assert len(u_batches) == 3
    u_inps = [i for batch in u_batches for i in batch]
    assert len(u_inps) == 8  # 2 BMP Chinese chars + 2 UTF-16 surrogates, down+up each
    assert all(i.ki.dwExtraInfo == _win32.OUR_TAG and i.ki.wVk == 0 for i in u_inps)


# ------------------------------------ Windows low-level hooks (WH_KEYBOARD_LL)
def test_windows_low_level_hooks_lifecycle_double_esc_and_preemption(monkeypatch):
    monkeypatch.setattr(interrupt, "sys", SimpleNamespace(platform="win32"))
    assert interrupt.esc_keycode() == 0x1B

    installed: dict[int, object] = {}
    unhooked: list[int] = []
    next_hook_calls: list[tuple] = []
    quit_posted = threading.Event()
    hook_ready = threading.Event()

    def set_hook(hook_id, proc, _hmod, _tid):
        installed[hook_id] = proc
        return 1000 + hook_id

    def unhook(handle):
        unhooked.append(handle)
        return True

    def call_next(hhk, n_code, wparam, lparam):
        next_hook_calls.append((n_code, wparam))
        return 0

    def get_msg(_msg_ptr, _hwnd, _min, _max):
        hook_ready.set()
        quit_posted.wait(timeout=2.0)
        return 0  # WM_QUIT

    def post_thread_msg(_tid, msg, _wp, _lp):
        if msg == interrupt_win.WM_QUIT:
            quit_posted.set()
        return True

    fake_user32 = SimpleNamespace(
        PeekMessageW=lambda *a: False,
        SetWindowsHookExW=set_hook,
        UnhookWindowsHookEx=unhook,
        CallNextHookEx=call_next,
        GetMessageW=get_msg,
        PostThreadMessageW=post_thread_msg,
    )
    fake_kernel32 = SimpleNamespace(
        GetModuleHandleW=lambda _name: 42,
        GetCurrentThreadId=lambda: 777,
    )

    ks = KillSwitch()
    seen_user_input: list[str] = []
    killed: list[bool] = []
    mon = interrupt.UserInputMonitor(
        ks,
        on_user_input=seen_user_input.append,
        on_kill=lambda: killed.append(True),
    )

    t = threading.Thread(
        target=interrupt_win.run_hook,
        args=(mon,),
        kwargs={"api": (fake_user32, fake_kernel32)},
        daemon=True,
    )
    mon._thread = t
    t.start()
    assert mon._ready.wait(2.0)
    assert hook_ready.wait(2.0)
    assert set(installed) == {interrupt_win.WH_KEYBOARD_LL, interrupt_win.WH_MOUSE_LL}

    kb_proc = installed[interrupt_win.WH_KEYBOARD_LL]
    ms_proc = installed[interrupt_win.WH_MOUSE_LL]

    # 1. Agent's own tagged events are ignored (no preemption, no kill)
    kb_proc(0, interrupt_win.WM_KEYDOWN, interrupt_win.KBDLLHOOKSTRUCT(0x1B, 1, 0, 0, _win32.OUR_TAG))
    kb_proc(0, interrupt_win.WM_KEYDOWN, interrupt_win.KBDLLHOOKSTRUCT(0x1B, 1, 0, 0, _win32.OUR_TAG))
    ms_proc(0, interrupt_win.WM_LBUTTONDOWN, interrupt_win.MSLLHOOKSTRUCT(wintypes.POINT(5, 5), 0, 0, 0, _win32.OUR_TAG))
    assert seen_user_input == []
    assert not ks.stopped

    # 2. Real human mouse click triggers preemption/takeover, listen-only passes through
    ms_proc(0, interrupt_win.WM_LBUTTONDOWN, interrupt_win.MSLLHOOKSTRUCT(wintypes.POINT(10, 20), 0, 0, 0, 0))
    assert seen_user_input == ["mouse_down"]

    # 3. Rapid double Esc kills immediately
    kb_proc(0, interrupt_win.WM_KEYDOWN, interrupt_win.KBDLLHOOKSTRUCT(0x1B, 1, 0, 0, 0))
    assert not ks.stopped
    kb_proc(0, interrupt_win.WM_KEYDOWN, interrupt_win.KBDLLHOOKSTRUCT(0x1B, 1, 0, 0, 0))
    assert ks.stopped and killed == [True]

    # Every event was passed to CallNextHookEx (strictly listen-only)
    assert len(next_hook_calls) == 6

    interrupt_win.stop_hook(mon, api=(fake_user32, fake_kernel32))
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert sorted(unhooked) == [1000 + interrupt_win.WH_KEYBOARD_LL, 1000 + interrupt_win.WH_MOUSE_LL]


# ----------------------------------------------- Windows UI Automation (act/ax)
def test_windows_uia_element_chain_password_privacy_and_press(monkeypatch):
    monkeypatch.setattr(ax, "sys", SimpleNamespace(platform="win32"))

    invoked = []
    toggled = []

    class FakeElem:
        def __init__(self, ctype, name, *, help_text="", aid="", value=None, is_password=False, rect=(0, 0, 100, 40), parent=None, patterns=None):
            self.CurrentControlType = ctype
            self.CurrentName = name
            self.CurrentHelpText = help_text
            self.CurrentAutomationId = aid
            self.CurrentIsPassword = is_password
            self.CurrentBoundingRectangle = SimpleNamespace(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])
            self._parent = parent
            self._patterns = dict(patterns or {})
            if value is not None:
                self._patterns[ax.UIA_VALUE_PATTERN_ID] = SimpleNamespace(CurrentValue=value)

        def GetCurrentPattern(self, pid):
            return self._patterns.get(pid)

    root = FakeElem(50033, "Desktop")
    window = FakeElem(50032, "Notepad", rect=(0, 0, 800, 600), parent=root)
    toolbar = FakeElem(50021, "Toolbar", rect=(0, 30, 800, 70), parent=window)
    btn = FakeElem(
        50000,
        "Save",
        help_text="Save file",
        rect=(10, 35, 90, 65),
        parent=toolbar,
        patterns={ax.UIA_INVOKE_PATTERN_ID: SimpleNamespace(Invoke=lambda: invoked.append("Save"))},
    )
    chk = FakeElem(
        50002,
        "Dark Mode",
        rect=(100, 35, 180, 65),
        parent=toolbar,
        patterns={ax.UIA_TOGGLE_PATTERN_ID: SimpleNamespace(Toggle=lambda: toggled.append("Dark Mode"))},
    )
    pwd = FakeElem(50004, "Password", value="super-secret", is_password=True, rect=(10, 100, 210, 130), parent=window)

    class FakeClient:
        def __init__(self, target):
            self._target = target
            self.ControlViewWalker = SimpleNamespace(GetParentElement=lambda el: el._parent)

        def ElementFromPoint(self, _pt):
            return self._target

        def GetRootElement(self):
            return root

        def CompareElements(self, a, b):
            return a is b

    # Walk button -> toolbar -> window (stops before Desktop root)
    chain = ax._element_chain_uia(50, 50, depth=4, client=FakeClient(btn))
    assert [(e.role, e.title) for e in chain] == [("Button", "Save"), ("ToolBar", "Toolbar"), ("Window", "Notepad")]
    assert (chain[0].x, chain[0].y, chain[0].w, chain[0].h) == (10.0, 35.0, 80.0, 30.0)
    assert chain[0].label() == "Button 'Save'"

    # Password value MUST NEVER be exposed
    pwd_chain = ax._element_chain_uia(50, 110, depth=2, client=FakeClient(pwd))
    assert pwd_chain[0].role == "Edit" and pwd_chain[0].title == "Password"
    assert pwd_chain[0].value == ""

    # press() dispatches InvokePattern / TogglePattern on Windows
    assert ax.press(chain[0]) is True
    assert invoked == ["Save"]
    assert ax.press(ax._describe_uia(chk)) is True
    assert toggled == ["Dark Mode"]

    # Fail-soft when UIA is unavailable
    monkeypatch.setattr(ax, "_uia_client", lambda: None)
    assert ax.element_chain(10, 10) == []
    assert ax.press(ax.AXElement(role="Button", title="None", ref=None)) is False


# ----------------------------- Windows prompts, Chinese instant, doctor, [win]
def test_windows_prompts_cover_planner_guide_and_background(monkeypatch):
    monkeypatch.setattr(prompt, "sys", SimpleNamespace(platform="win32"))
    planner = prompt.system_prompt()
    assert "Windows" in planner and "ctrl+l" in planner and "alt+f4" in planner
    assert "Spotlight" not in planner and "cmd+" not in planner and "macOS" not in planner

    guide = prompt.system_prompt(guide=True)
    assert "Windows PC" in guide and "Mac" not in guide

    frame = Frame(b"", 1280, 720, 1.0, display=DisplayGeometry(1, 0, 0, 1920, 1080, 1.0))
    ctx = prompt.build_context(
        task="test", frame=frame, turn=1, max_turns=4, held="none", confirmed=[], feedback=[], background=True
    )
    assert "1920x1080 px" in ctx
    assert "Start (win), alt+tab" in ctx
    assert "Spotlight" not in ctx


@pytest.mark.parametrize(
    "text, kind, extra",
    [
        ("向下滚动", "scroll", dict(dy=360)),
        ("请帮我往下滚5次。", "scroll", dict(dy=600)),
        ("往上翻两下", "scroll", dict(dy=-240)),
        ("下滑一点", "scroll", dict(dy=120)),
        ("向下滚动很多", "scroll", dict(dy=960)),
        ("下一个标签页", "press", dict(keys=("control", "tab"))),
        ("切换到上一个标签", "press", dict(keys=("control", "shift", "tab"))),
        ("新建标签页", "press", dict(keys=("control", "t"))),
        ("放大", "press", dict(keys=("control", "="))),
        ("缩小页面", "press", dict(keys=("control", "-"))),
        ("复制", "press", dict(keys=("control", "c"))),
        ("粘贴", "press", dict(keys=("control", "v"))),
        ("撤销", "press", dict(keys=("control", "z"))),
        ("刷新页面", "press", dict(keys=("control", "r"))),
        ("按下 ctrl+l", "press", dict(keys=("control", "l"))),
        ("按回车", "press", dict(keys=("return",))),
        ("点击这里", "click", dict(count=1, button="left")),
        ("双击", "click", dict(count=2, button="left")),
        ("右键点击这里", "click", dict(count=1, button="right")),
        ('输入 "你好世界"', "type", dict(text="你好世界")),
        ("输入「测试123」", "type", dict(text="测试123")),
        ("输入 hello", "type", dict(text="hello")),
        ("打开 记事本", "open", dict(text="记事本")),
        ("帮我打开微信软件", "open", dict(text="微信")),
        ("启动 Chrome", "open", dict(text="Chrome")),
        ("打开下载文件夹", "open", dict(text="下载")),
    ],
)
def test_chinese_instant_commands_on_windows(monkeypatch, text, kind, extra):
    monkeypatch.setattr(instant, "sys", SimpleNamespace(platform="win32"))
    m = instant.match(text)
    assert m is not None and m.kind == kind, f"{text!r} -> {m}"
    for k, v in extra.items():
        assert getattr(m, k) == v
    # Planned line is valid in the command grammar (clicks need a pointer).
    ptr = (100, 100) if kind == "click" else None
    lines = instant.plan(m, 1280, 720, ptr)
    assert len(lines) == 1
    assert isinstance(parse_line(lines[0], width=1280, height=720), Command)


def test_chinese_repeat_and_complex_tasks_go_to_model(monkeypatch):
    monkeypatch.setattr(instant, "sys", SimpleNamespace(platform="win32"))
    last = (10.0, 0, 360)
    again = instant.match("再来一次", last_scroll=last, now=15.0)
    assert again is not None and again.kind == "repeat" and again.scale == 1.0
    little = instant.match("再稍微一点点", last_scroll=last, now=16.0)
    assert little is not None and little.kind == "repeat" and little.scale == 0.5
    assert instant.match("再来一次", last_scroll=last, now=30.0) is None

    for complex_task in [
        "打开设置并开启深色模式",
        "点击发送按钮",
        "往下滚然后点击购买",
        "输入给老板的周报",
        "打开一个新的标签页然后搜索天气",
        "帮我查一下明天北京的天气",
        "点",
        "打开它",
    ]:
        assert instant.match(complex_task) is None, complex_task

    # Dangerous typed shell command via Chinese instant command is still denied by SafetyGate.
    monkeypatch.setattr("freefall.safety.gate.sys", SimpleNamespace(platform="win32"))
    danger = instant.plan(instant.match('输入 "del /f /s /q *"'), 640, 400)[0]
    verdict = asyncio.run(SafetyGate(mode="off").check(parse_line(danger)))
    assert verdict.action == "deny"


def test_windows_doctor_checks_and_pyproject_win_extra(monkeypatch):
    monkeypatch.setattr(cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ax, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(_win32, "ensure_dpi_aware", lambda: None)

    perm_rows = cli._perm_checks()
    assert [name for name, _, _ in perm_rows] == ["Screen capture", "Input injection", "Microphone"]

    monkeypatch.setattr(ax, "_is_trusted_uia", lambda: True)
    env_rows = cli._windows_env_checks()
    assert dict((name, status) for name, status, _ in env_rows) == {
        "DPI awareness": "ok",
        "Win32 hooks": "ok",
        "UI Automation": "ok",
    }

    monkeypatch.setattr(ax, "_is_trusted_uia", lambda: False)
    env_rows_opt = dict((name, (status, why)) for name, status, why in cli._windows_env_checks())
    assert env_rows_opt["UI Automation"][0] == "optional"
    assert "voxpilot[win]" in env_rows_opt["UI Automation"][1]

    fixes = cli.doctor_fixes(perm_rows, set(), set(), Config())
    assert len(fixes) == 1
    assert "$env:OPENROUTER_API_KEY" in fixes[0]
    assert "x-apple.systempreferences" not in fixes[0]

    # Verify VoxPilot metadata, voxpilot CLI script, and [win] extra in pyproject.toml.
    root = Path(__file__).resolve().parents[1]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["name"] == "voxpilot"
    assert "voxpilot" in pyproject["project"]["scripts"]
    win_deps = pyproject["project"]["optional-dependencies"]["win"]
    assert any("comtypes" in dep and "win32" in dep for dep in win_deps)

    # Verify compliant MIT license (dual copyright) and third-party notices.
    license_text = (root / "LICENSE").read_text(encoding="utf-8")
    assert "mmlong818" in license_text and "Freefall contributors" in license_text
    assert (root / "THIRD_PARTY_NOTICES.md").is_file()

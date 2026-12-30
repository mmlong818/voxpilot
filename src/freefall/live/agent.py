"""The always-on live session: one realtime model hears the user and watches
the screen; its function calls become Freefall line commands.

    mic PCM ──────────────┐
    screen frames (≤fps) ─┼─> LiveBackend (Gemini Live / OpenAI Realtime / Qwen)
                          │         │ tool calls          │ transcripts, audio
                          │         v                     v
                          │   act / find / check / say / task   -> client bubble, speaker
                          │     │      │      │            └─ delegate -> planner loop
                          │     │      │      └─ Decider (Decisions API)
                          │     │      └─ Resolver: AX tree -> grounding model
                          │     └─ Session.live_act -> safety gate -> computer.commands
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

from PIL import Image, ImageChops

from ..commands import POINTER, Command, Rejected, parse_line
from ..decide.base import Question
from ..types import Frame, ToolSpec
from .base import LiveBackend, LiveEvent, Usage
from .resolve import Found, Resolver

LIVE_PROMPT = f"""You are VoxPilot, a voice and screen assistant on the user's {"Windows PC" if sys.platform == "win32" else "Mac"}. You hear the user live and see their screen as a video (about one frame per second; the newest frame is the current screen).

Act with tools as soon as the request is clear, even mid-sentence; harmless steps need no permission. Keep spoken/text replies to a few words in the user's language (Chinese if the user speaks Chinese) and never read out coordinates or mention internal planner/backend terms.

TWO-LAYER DELEGATION & LIVE STEERING RULE (Codex Voice architecture):
- Fast single-step visible actions (`open`, `close`, `quit`, `scroll`, one obvious visible button click, simple shortcut) -> execute directly with `act`.
- ANY multi-step desktop workflow (creating/renaming/moving files or folders on Desktop or Explorer, right-click cascading menus like 右键→新建→文本文档, filling multi-field forms, changing app/system settings, cross-app tasks, searching & inspecting details) -> delegate IMMEDIATELY via `task(op="delegate", text="<exact complete user request>")` and reply briefly (e.g. "好的，我来帮你处理。").
- While a delegated task is running, if the user adds instructions, corrects a name, or changes direction -> call `task(op="steer", text="<user correction>")` immediately so the running agent adapts in place without stopping!

Tools:
- act(lines): run command lines in order, one per item:
    click @"target"         right_click @"target"   double @"target"
    hover @"target"         move @"target"          drag @"from" @"to"
    scroll down             scroll up               scroll down 5      scroll @"area" 0 360
    type "text"             press enter             press {"win+d (show desktop)" if sys.platform == "win32" else "cmd+f3"}
    press {"ctrl" if sys.platform == "win32" else "cmd"}+r (refresh)     press {"ctrl" if sys.platform == "win32" else "cmd"}+a (select all)   press {"ctrl" if sys.platform == "win32" else "cmd"}+c / +v
    press f2 (rename)       press escape            press pagedown / pageup
    open "AppName"          close "tab" / "window" / "AppName"     quit "AppName"     wait 300
  @"target" is a short description of a visible element ("search field", "Search button", "桌面空白处", "新建", "文本文档"); VoxPilot locates it. A ref from find (@t1) also works. Never write pixel coordinates for clicks.
  WINDOWS DESKTOP & RIGHT-CLICK MENU RULE:
    - To create a file/folder on the Desktop (e.g. 在桌面新建 txt 文档 / 文件夹): prefer `task(op="delegate", text="...")`. If doing it directly with `act`: (1) if windows cover the desktop, call `act(["press {"win+d" if sys.platform == "win32" else "cmd+f3"}"])` and wait for the fresh frame; (2) call `act(["right_click @\\"桌面空白处\\""])` and stop that call so the context menu appears; (3) call `act(["hover @\\"新建\\"", "wait 350"])` to expand the cascading submenu; (4) call `act(["click @\\"文本文档\\""])`, then `type "name"` and `press enter`.
  SCROLL vs PAGE-TURN RULE (STRICT — applies to PDFs, docs, and webpages):
    - 滚动（向下滚动 / 往下滚 / 向下翻 / 向下滑 / scroll down — WITHOUT '页'/'page'）-> ALWAYS use mouse wheel `scroll down` / `scroll up` (3 wheel clicks ≈ 1/3 screen, never skips the bottom half of a PDF page!), or `scroll down 1` / `scroll up 1` for 滚一格 / 滚一点. NEVER emit `press pagedown` / `press pageup` unless the user explicitly says 翻页 / 下一页 / 上一页 / page down / page up!
    - 翻页（向下翻页 / 往下翻页 / 下一页 / 向上翻页 / 上一页 / page down / page up）-> use `press pagedown` / `press pageup` to jump a full page.
  To go to a website in a browser: either call `act(["press {"ctrl" if sys.platform == "win32" else "cmd"}+l", "type \"bilibili.com\"", "press enter"])` or `act(["open \"https://bilibili.com\""])` directly — faster and more reliable than clicking the address bar.
  APP-LIST-FIRST RULE: When the user asks to open an app or service (e.g. 浏览器, 邮箱/邮件, 音乐, 微信, 网龙99U, 计算器), ALWAYS check User Habit Memory and the Local Installed Apps list below FIRST and call `act(["open \"AppName\""])` directly (`open` supports Chinese numeral & fuzzy matching — try `open "<app name>"` first even if speech transcribed numbers in Chinese characters!). Only open the user's single Default Browser for a website/bookmark if no matching local app exists. NEVER launch two different browsers (never open Chrome and Edge together).
  INSTANT CLOSE / TRAY QUIT RULE: Never waste time clicking tiny 'X' buttons or hunting bottom-right tray icons!
    - 关闭页面 / 退出页面 -> `act(["close \"tab\""])`
    - 关闭 / 退出当前展开的窗口 -> `act(["close \"window\""])`
    - 关闭/退出指定软件 -> `act(["close \"AppName\""])` (closes its expanded window, or exits its tray process if minimized to tray)
    - 彻底退出 / 关掉后台或右下角托盘驻留软件 -> `act(["quit \"AppName\""])`
  SINGLE-CLICK vs DOUBLE-CLICK RULE (CRITICAL — differs by app and UI element):
    - SINGLE-CLICK (`click @"..."`): explicit buttons (`播放按钮`, `播放全部`, `暂停`, `上一首/下一首`, `下载`, `确定`, `发送`), toolbar icons, hyperlinks, browser tabs, checkboxes, menus, and text inputs.
    - DOUBLE-CLICK (`double @"..."`): song/track rows inside music players (网易云音乐 / QQ音乐 / 酷狗 / Spotify 歌单或搜索列表里的歌曲行 — single-clicking a song row ONLY selects/highlights it and does NOT play!), Desktop icons/shortcuts, and File Explorer files/folders!
  VERIFY-BEFORE-REPORTING RULE (STRICT):
    - NEVER say "已播放 / 已打开 / 已完成" blindly just because `act` returned `ok: true`!
    - ALWAYS inspect the returned `verification` field and the freshly pushed post-action screenshot BEFORE speaking!
    - If `verification.outcome` is `"selected_only"` or `"no_change"` (or you still see the Play `▶` icon / paused state / unopened item on the fresh screenshot):
      * When `verification.suggest_double_click` is `true` (e.g. a single click on a song row in 网易云音乐 only highlighted it), IMMEDIATELY retry with `act(["double @\"...\""])` (or click an explicit Play button), then verify again on the fresh frame!
      * Only tell the user it is running/done once the screen visibly confirms the expected outcome (e.g. bottom player bar switched to playing/pause `⏸`, song title/progress updated, or window opened).
  To fill a field: click @"the field", then type "text", then press enter if it should submit.
- find(target): check whether an element exists and where; returns a ref like t1.
- check(question): yes/no question about the current screen, answered by a fast verifier. Use it to confirm an outcome instead of guessing.
- say(text): show a short message on screen (for things the user must read).
- task(op, text):
    * op "delegate": hand any multi-step desktop or cross-app job to the visual execution agent (runs while you keep talking; auto-steers if a task is already active; notifies you when finished).
    * op "steer": redirect or refine an active running task live without stopping it.
    * op "add": save a task for later; op "status": list tasks; op "stop": stop the active task.

If a tool fails, fix it or tell the user in a few words. If the user corrects you, follow the correction immediately. Spelled letters ("J E V") mean that exact word."""

ACT_LINE_LIMIT = 12

TOOLS = [
    ToolSpec(
        "act",
        "Run VoxPilot command lines in order (click @\"target\", right_click @\"target\", double @\"target\", hover @\"target\", drag @\"from\" @\"to\", type \"text\", press KEY, scroll, open, close, quit, wait). Use @\"description\" or a find ref instead of coordinates.",
        {
            "type": "object",
            "properties": {
                "lines": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": f"One command per item, at most {ACT_LINE_LIMIT} per call.",
                }
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "find",
        "Locate a visible UI element or blank area by description. Returns a ref (t1, t2...) for act, or found=false.",
        {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    ),
    ToolSpec(
        "check",
        "Ask a fast verifier a yes/no question about the current screen, e.g. 'Does the result list show Jev?'.",
        {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    ),
    ToolSpec(
        "say",
        "Show a short message to the user on screen.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    ),
    ToolSpec(
        "task",
        "Multi-step task delegation and live steering. op: delegate (run multi-step desktop workflow), steer (redirect active task live), add, status, stop.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["delegate", "steer", "add", "status", "stop"]},
                "text": {"type": "string"},
            },
            "required": ["op"],
        },
    ),
]

REF = re.compile(r'@(?:"([^"]+)"|\'([^\']+)\'|(t\d+)\b)')
RAW_TOLERANCE_PX = 16


@dataclass
class LiveMetrics:
    started_t: float = 0.0
    frames_sent: int = 0
    frames_skipped: int = 0
    crops_sent: int = 0
    audio_s: float = 0.0
    audio_skipped_s: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    decisions: int = 0
    decision_tokens: int = 0
    interrupts: int = 0
    errors: list[str] = field(default_factory=list)
    speech_events: list[tuple[float, bool]] = field(default_factory=list)


def pcm_rms(pcm: bytes) -> float:
    """Normalized RMS energy (0..1) of a 16-bit little-endian PCM chunk."""
    import array
    import math

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2][:4800])  # first 100 ms is plenty
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a[::4]) / len(a[::4])) / 32768


def voiced(pcm: bytes, threshold: float = 0.01) -> bool:
    """Cheap energy check on PCM16LE (RMS over full scale)."""
    return pcm_rms(pcm) > threshold


class AdaptiveVAD:
    """Noise-adaptive Voice Activity Detector (ignores steady laptop fan hum & transient clicks).

    Learns ambient background noise via an exponential moving average while quiet,
    requires `min_speech_chunks` consecutive voiced frames before opening the gate
    (rejecting single mouse clicks / keyboard taps), and keeps a short hangover
    window after speech ends so trailing syllables are never clipped.
    """

    def __init__(
        self,
        *,
        base_threshold: float = 0.010,
        snr_ratio: float = 2.4,
        hangover_s: float = 1.25,
        alpha: float = 0.08,
        min_speech_chunks: int = 1,
    ) -> None:
        self.base_threshold = base_threshold
        self.snr_ratio = snr_ratio
        self.hangover_s = hangover_s
        self.alpha = alpha
        self.min_speech_chunks = max(1, int(min_speech_chunks))
        self.noise_floor = 0.003
        self._last_speech_t = -1e9
        self._voiced_streak = 0

    @property
    def threshold(self) -> float:
        return max(self.base_threshold, self.noise_floor * self.snr_ratio)

    def process(self, pcm: bytes, now: float) -> tuple[bool, bool]:
        """Return `(should_send, is_active_speech)` for one PCM chunk."""
        rms = pcm_rms(pcm)
        in_hangover = (now - self._last_speech_t) <= self.hangover_s
        if rms > self.threshold:
            self._voiced_streak += 1
            clear_speech = rms >= max(self.threshold * 1.8, 0.03)
            if in_hangover or clear_speech or self._voiced_streak >= self.min_speech_chunks:
                self._last_speech_t = now
                return True, True
            return False, False
        self._voiced_streak = 0
        # Adapt background noise floor slowly while non-speech (handles fan hum).
        self.noise_floor = (1.0 - self.alpha) * self.noise_floor + self.alpha * min(rms, 0.08)
        return in_hangover, False


def diff_box(prev: Image.Image | None, cur: Image.Image, threshold: int = 24) -> tuple[float, tuple[int, int, int, int] | None]:
    """(changed fraction 0..1, bounding box in `cur` pixels) between frames."""
    if prev is None or prev.size != cur.size:
        return 1.0, (0, 0, cur.width, cur.height)
    w = 160
    h = max(1, round(cur.height * w / cur.width))
    a = prev.convert("L").resize((w, h))
    b = cur.convert("L").resize((w, h))
    d = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
    box = d.getbbox()
    if box is None:
        return 0.0, None
    sx, sy = cur.width / w, cur.height / h
    full = (int(box[0] * sx), int(box[1] * sy), int(box[2] * sx) + 1, int(box[3] * sy) + 1)
    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
    return frac, full


class LiveAgent:
    def __init__(
        self,
        session,
        backend: LiveBackend,
        resolver: Resolver,
        decider,
        *,
        crop_below: float = 0.35,
        keepalive_s: float = 60.0,
        idle_gap_s: float = 3.0,
        busy_hold_s: float = 4.0,
        smart_vad: bool = True,
        idle_auto_stop_s: float = 300.0,
        cost_warn_s: float = 600.0,
    ):
        self.s = session
        self.backend = backend
        self.resolver = resolver
        self.decider = decider
        self.crop_below = crop_below
        self.keepalive_s = keepalive_s
        # Frame pacing (LiveKit/Skydive ModelVideoCadence-style): the backend's max fps
        # while the user speaks or the agent acts, one frame per `idle_gap_s` otherwise,
        # and an immediate `force_next_frame()` push right after an action lands.
        self.idle_gap_s = idle_gap_s
        self.busy_hold_s = busy_hold_s
        self.smart_vad = bool(smart_vad)
        self.idle_auto_stop_s = float(idle_auto_stop_s or 0.0)
        self.cost_warn_s = float(cost_warn_s or 0.0)
        self._cost_warned = False
        self.vad = AdaptiveVAD()
        self.last_voice_t = -1e9
        self.last_tool_t = -1e9
        self.trace: list[dict[str, Any]] = []
        self.metrics = LiveMetrics()
        self.refs: dict[str, Found] = {}
        self.tasks: set[asyncio.Task] = set()
        self.loops: list[asyncio.Task] = []
        self.audio_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=500)
        self.act_lock = asyncio.Lock()
        # Bumped when an act line is denied; queued act calls abort cleanly.
        self.denials = 0
        self.last_act_t: float | None = None
        self._force_frame = asyncio.Event()
        self.agent_text = ""
        self.user_text = ""
        self.closed = False

    def force_next_frame(self) -> None:
        """Wake the video pump immediately after an action lands (Skydive forceNextFrame)."""
        self._force_frame.set()

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        prompt = LIVE_PROMPT
        if getattr(self.s, "host_exec", False):
            try:
                from ..app_catalog import get_app_catalog
                from ..memory import get_memory_hub

                catalog_hint = get_app_catalog(self.s.cfg.data_dir).prompt_summary(max_apps=90)
                if catalog_hint:
                    prompt = prompt + "\n\n" + catalog_hint
                active_app = self.s._current_app_name() if hasattr(self.s, "_current_app_name") else ""
                for mh in get_memory_hub(self.s.cfg.data_dir).prompt_hints([active_app] if active_app else []):
                    prompt = prompt + "\n\n" + mh
                if hasattr(self.s, "_self_window_exclusion_hint"):
                    self_hint = self.s._self_window_exclusion_hint()
                    if self_hint:
                        prompt = prompt + "\n\n" + self_hint
                from ..browser_cdp import read_clean_browser_snapshot

                dom_snap = await read_clean_browser_snapshot(timeout_s=0.35)
                if dom_snap is not None:
                    prompt = prompt + "\n\n" + dom_snap.prompt_summary()
            except Exception:
                pass
        custom = getattr(self.s, "custom_instructions", "")
        if custom:
            prompt = prompt + "\n\nUser custom instructions (standing preferences): " + custom
        await self.backend.connect(prompt, TOOLS)
        self.metrics.started_t = self.s.clock.now()
        self.loops = [
            asyncio.create_task(self._events()),
            asyncio.create_task(self._frames()),
            asyncio.create_task(self._audio()),
            asyncio.create_task(self._guard()),
        ]

    async def _guard(self) -> None:
        """Idle auto-pause & session duration cost guard to protect the user's API credits."""
        if self.idle_auto_stop_s <= 0 and self.cost_warn_s <= 0:
            return
        poll = min(
            10.0,
            max(
                0.05,
                min(
                    [v / 3.0 for v in (self.idle_auto_stop_s, self.cost_warn_s) if v > 0],
                    default=10.0,
                ),
            ),
        )
        while not self.closed:
            await asyncio.sleep(poll)
            if self.closed:
                return
            now = self.s.clock.now()
            last_active = max(self.metrics.started_t, self.last_voice_t, self.last_tool_t)
            if (
                self.idle_auto_stop_s > 0
                and not self.tasks
                and (now - last_active) >= self.idle_auto_stop_s
            ):
                mins = max(1, round(self.idle_auto_stop_s / 60))
                await self.s.emit(
                    "say",
                    text=f"实时语音已连续 {mins} 分钟无对话，为节省您的 API 额度已自动暂停；需要时随时再点麦克风开启。",
                )
                if self.s.live is self:
                    await self.s.live_stop()
                return
            if (
                self.cost_warn_s > 0
                and not self._cost_warned
                and (now - self.metrics.started_t) >= self.cost_warn_s
            ):
                self._cost_warned = True
                mins = max(1, round(self.cost_warn_s / 60))
                await self.s.emit(
                    "say",
                    text=f"省钱提醒：实时语音已持续运行 {mins} 分钟，如暂不需要可点悬浮条麦克风暂停。",
                )

    async def close(self) -> None:
        self.closed = True
        self.cancel_tools()
        # A provider disconnect initiates shutdown from the event loop task itself.
        others = [t for t in self.loops if t is not asyncio.current_task()]
        for t in others:
            t.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        await self.backend.close()

    def cancel_tools(self) -> list[asyncio.Task]:
        current = asyncio.current_task()
        cancelled: list[asyncio.Task] = []
        for t in list(self.tasks):
            if t is not current:
                t.cancel()
                cancelled.append(t)
        return cancelled

    def feed_audio(self, pcm: bytes) -> None:
        """Client mic PCM16 24 kHz. Never blocks the receive loop."""
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            pass

    # ------------------------------------------------------------------- pumps
    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            if pcm is None:
                return
            chunk_s = len(pcm) / 2 / 24000
            now = self.s.clock.now()
            if self.smart_vad:
                should_send, active = self.vad.process(pcm, now)
                if active:
                    self.last_voice_t = now
                if not should_send:
                    self.metrics.audio_skipped_s += chunk_s
                    continue
            else:
                if voiced(pcm):
                    self.last_voice_t = now
            self.metrics.audio_s += chunk_s
            await self.backend.send_audio(pcm, 24000)

    def frame_gap(self) -> float:
        """Seconds between frames right now (see __init__)."""
        now = self.s.clock.now()
        busy = now - self.last_voice_t < 1.0 or now - self.last_tool_t < self.busy_hold_s or bool(self.tasks)
        fast = 1.0 / max(0.05, self.backend.max_fps)
        return fast if busy else max(fast, self.idle_gap_s)

    async def _frames(self) -> None:
        """Change-gated frames at <= the backend's fps (paced by activity);
        crops of small changes for backends that bill each image separately."""
        ring = self.s.ring
        last_seq, last_sent, prev = 0, -1e9, None
        while True:
            f = await ring.wait_for(lambda f: f.seq > last_seq, timeout=5)
            if f is None:
                f = ring.newest()
                idle = getattr(self.backend, "idle_s", 0.0)
                if f is not None and prev is not None and idle > self.keepalive_s:
                    await self.backend.send_frame(f)  # keeps the 120 s idle timer away
                continue
            # Wait out the gap, but wake immediately on force_next_frame() or speech.
            forced = False
            while (wait := self.frame_gap() - (time.monotonic() - last_sent)) > 0:
                if self._force_frame.is_set():
                    forced = True
                    break
                await asyncio.sleep(min(wait, 0.08))
            if self._force_frame.is_set():
                forced = True
                self._force_frame.clear()
            f = ring.newest()
            last_seq = f.seq
            try:
                with Image.open(BytesIO(f.jpeg)) as im:
                    img = im.convert("RGB")
            except Exception:
                continue
            frac, box = diff_box(prev, img)
            if box is None and not forced:
                self.metrics.frames_skipped += 1
                continue
            send, note = f, ""
            if box is not None and self.backend.prefers_crops and prev is not None and frac < self.crop_below:
                send, note = self._crop(f, img, box)
                self.metrics.crops_sent += 1
            if await self.backend.send_frame(send, note):
                self.metrics.frames_sent += 1
                last_sent = time.monotonic()
                prev = img

    def _crop(self, f: Frame, img: Image.Image, box) -> tuple[Frame, str]:
        x0, y0, x1, y1 = box
        pad = 24
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
        buf = BytesIO()
        img.crop((x0, y0, x1, y1)).save(buf, "JPEG", quality=75)
        note = f"Screen update: only the region x={x0} y={y0} w={x1 - x0} h={y1 - y0} of the {img.width}x{img.height} screen changed; this image is that region."
        return Frame(buf.getvalue(), x1 - x0, y1 - y0, f.t, seq=f.seq, meta=dict(f.meta, crop=[x0, y0, x1 - x0, y1 - y0])), note

    async def _events(self) -> None:
        async for ev in self.backend.events():
            try:
                await self._on_event(ev)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            if ev.kind == "closed":
                if self.s.live is self:
                    await self.s.live_stop(disconnected=True)
                return

    async def _on_event(self, ev: LiveEvent) -> None:
        s = self.s
        if ev.kind == "tool_call":
            t = asyncio.create_task(self._tool(ev))
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)
        elif ev.kind == "transcript_in":
            raw_text = (self.user_text + ev.text) if not ev.final else ev.text
            if ev.final:
                from ..audio.stt import clean_transcript

                cleaned = clean_transcript(raw_text)
                self.user_text = cleaned
                if not cleaned:
                    return
            else:
                self.user_text = raw_text
            self.trace.append({"t": round(s.clock.now(), 3), "user": self.user_text[-200:]})
            await s.emit("live.transcript", role="user", text=self.user_text[-400:], final=ev.final)
        elif ev.kind == "transcript_out":
            self.agent_text += ev.text
            await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=False)
        elif ev.kind == "audio_out":
            await s.emit_media(3, ev.audio)
        elif ev.kind == "activity":
            self.metrics.speech_events.append((s.clock.now(), ev.active))
            self.trace.append({"t": round(s.clock.now(), 3), "vad": "start" if ev.active else "end"})
            if ev.active:
                self.user_text = ""
            await s.emit("live.activity", who="user", active=ev.active)
        elif ev.kind == "interrupted":
            self.metrics.interrupts += 1
            await s.emit("live.activity", who="agent", active=False, interrupted=True)
        elif ev.kind == "turn_complete":
            if self.agent_text.strip():
                self.trace.append({"t": round(s.clock.now(), 3), "agent": self.agent_text[-200:]})
                await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=True)
            self.agent_text = ""
        elif ev.kind == "usage" and ev.usage:
            self.metrics.usage.add(ev.usage)
        elif ev.kind == "error":
            self.metrics.errors.append(ev.text[:200])
            await s.emit("error", code="live", message=f"实时音视频提示：{ev.text[:180]}")

    # ------------------------------------------------------------------- tools
    async def _tool(self, ev: LiveEvent) -> None:
        t0 = self.s.clock.now()
        self.last_tool_t = t0
        handler = {"act": self.tool_act, "find": self.tool_find, "check": self.tool_check, "say": self.tool_say, "task": self.tool_task}.get(ev.name)
        try:
            result = await handler(**ev.args) if handler else {"ok": False, "error": f"unknown tool {ev.name}"}
        except asyncio.CancelledError:
            result = {"ok": False, "error": "stopped by the user"}
            await self._reply(ev, result)
            raise
        except TypeError as exc:
            result = {"ok": False, "error": f"bad arguments: {exc}"[:200]}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        done = self.s.clock.now()
        self.last_tool_t = done
        self.metrics.tool_calls.append({"t": t0, "done_t": done, "name": ev.name, "args": ev.args, "ok": bool(result.get("ok", True))})
        self.trace.append({"t": round(t0, 3), "ms": round((done - t0) * 1000), "tool": ev.name, "args": ev.args, "result": result})
        await self._reply(ev, result)

    async def _reply(self, ev: LiveEvent, result: dict) -> None:
        try:
            await self.backend.send_tool_result(ev.call_id, ev.name, result)
        except Exception as exc:
            self.metrics.errors.append(f"tool reply: {exc}"[:200])

    def _ref(self, found: Found) -> str:
        key = f"t{len(self.refs) + 1}"
        self.refs[key] = found
        return key

    async def tool_find(self, target: str = "") -> dict:
        cap = getattr(self.s, "capture", None)
        if cap is not None and hasattr(cap, "refresh_display_now"):
            await asyncio.to_thread(cap.refresh_display_now)
        f = await self.resolver.find(target, wait_s=0.6)
        if f is None:
            return {"ok": True, "found": False, "target": target}
        frame = self.s.ring.newest()
        params = {"x": f.x - 14, "y": f.y - 14, "w": 28, "h": 28}
        if frame is not None:
            params["frame_w"] = int(frame.width)
            params["frame_h"] = int(frame.height)
        await self.s.emit("ink.draw", shape="circle", params=params, color="#4285ff", ttl_ms=900)
        return {"ok": True, "found": True, "ref": self._ref(f), "label": f.label, "via": f.via}

    async def _resolve_line(self, line: str) -> tuple[str | None, str | None]:
        """Replace all @"target" / @tN refs on a line with coordinates. Returns (line, error)."""
        had_ref = False
        if REF.search(line):
            cap = getattr(self.s, "capture", None)
            if cap is not None and hasattr(cap, "refresh_display_now"):
                await asyncio.to_thread(cap.refresh_display_now)
        frame = self.s.ring.newest()
        fw = frame.width if frame else None
        fh = frame.height if frame else None
        low_head = line.lstrip().lower()
        is_scroll = low_head.startswith("scroll")
        resolved_count = 0
        while resolved_count < 4:
            m = REF.search(line)
            if not m:
                break
            had_ref = True
            resolved_count += 1
            desc = m.group(1) or m.group(2)
            if desc:
                f = await self.resolver.find(desc)
                if f is None:
                    if is_scroll:
                        # Scrolling a generic area (e.g. @"webpage" / @"页面") should never fail
                        # just because the page isn't a named button: scroll at screen center.
                        cx = (fw // 2) if fw else 640
                        cy = (fh // 2) if fh else 360
                        line = line[: m.start()] + f"{cx} {cy}" + line[m.end():]
                    else:
                        return None, f"could not find {desc!r} on screen"
                else:
                    self._ref(f)
                    line = line[: m.start()] + f"{f.x} {f.y}" + line[m.end():]
            else:
                f = self.refs.get(m.group(3))
                if f is None:
                    if is_scroll:
                        cx = (fw // 2) if fw else 640
                        cy = (fh // 2) if fh else 360
                        line = line[: m.start()] + f"{cx} {cy}" + line[m.end():]
                    else:
                        return None, f"unknown ref {m.group(3)}"
                else:
                    line = line[: m.start()] + f"{f.x} {f.y}" + line[m.end():]
        p = parse_line(line, width=fw, height=fh)
        if isinstance(p, Rejected):
            return None, f"bad line {line!r}: {p.reason}"
        if p is None:
            return None, f"not a command: {line!r}"
        if p.verb == "scroll":
            dx = int(p.args["dx"])
            dy = int(p.args["dy"])
            # Live models sometimes emit small wheel-notch counts (e.g. `scroll @"page" 0 5`).
            # Convert small notch counts (1..20) into visible pixel deltas (~120 px per notch).
            if 1 <= abs(dx) <= 20:
                dx = max(-3600, min(3600, dx * 120))
            if 1 <= abs(dy) <= 20:
                dy = max(-3600, min(3600, dy * 120))
            return f"scroll {p.args['x']} {p.args['y']} {dx} {dy}", None
        if not had_ref and p.verb in POINTER:
            x, y = p.args.get("x", p.args.get("x1")), p.args.get("y", p.args.get("y1"))
            near = any(abs(f.x - x) <= RAW_TOLERANCE_PX and abs(f.y - y) <= RAW_TOLERANCE_PX for f in self.refs.values())
            if not near:
                return None, f"{line!r}: use @\"description\" or a find ref, not raw coordinates"
        if p.verb == "click" and p.args.get("button") == "right" and low_head.startswith(("right_click", "rightclick")):
            cnt = int(p.args.get("count", 1) or 1)
            suffix = f" x{cnt}" if cnt > 1 else ""
            return f"click {p.args['x']} {p.args['y']} right{suffix}", None
        if p.verb == "move" and low_head.startswith(("hover", "mouse_move")):
            return f"move {p.args['x']} {p.args['y']}", None
        return line, None

    async def tool_act(self, lines: list[str] | str = ()) -> dict:
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        # Refuse oversized batches up front so a partial run is never retried blindly.
        if len(lines) > ACT_LINE_LIMIT:
            return {"ok": False, "done": [], "error": f"act accepts at most {ACT_LINE_LIMIT} lines. No lines ran."}
        batch = tuple(lines)
        done: list[str] = []
        denials = self.denials
        before_frame = self.s.ring.newest()
        last_raw_line = ""
        last_parsed: Command | None = None
        async with self.act_lock:
            if self.denials != denials:
                return {
                    "ok": False,
                    "done": done,
                    "error": "skipped: an earlier action was denied, so this one did not run",
                }
            for line in batch:
                raw_line = line.strip()
                resolved, err = await self._resolve_line(raw_line)
                if err:
                    self._record_live_outcome(raw_line, succeeded=False, note=err)
                    return {"ok": False, "done": done, "error": err}
                cur_f = self.s.ring.newest()
                parsed_cmd = parse_line(
                    resolved,
                    width=cur_f.width if cur_f else None,
                    height=cur_f.height if cur_f else None,
                )
                out = await self.s.live_act([resolved])
                status = out[-1] if out else "no result"
                done.append(status)
                self.last_act_t = self.s.clock.now()
                self.force_next_frame()
                if "denied" in status or "error" in status or "skipped" in status or "busy" in status:
                    self._record_live_outcome(raw_line, succeeded=False, note=status)
                    if "denied" in status:
                        self.denials += 1
                    return {"ok": False, "done": done, "error": status}
                last_raw_line = raw_line
                if isinstance(parsed_cmd, Command):
                    last_parsed = parsed_cmd

        # Post-action visual verification: capture & push a fresh frame so the model inspects
        # real screen state (e.g. player switched to playing vs. song row merely highlighted).
        verification: dict | None = None
        if (
            before_frame is not None
            and len(before_frame.jpeg) > 32
            and isinstance(last_parsed, Command)
            and last_parsed.verb in ("click", "double", "el_press", "open", "close", "press")
        ):
            from ..verify import verify_action_effect

            after_frame = await self.s.ring.wait_for(
                lambda f: f.seq > before_frame.seq, timeout=0.38
            )
            if after_frame is None:
                after_frame = self.s.ring.newest()
            click_xy = (
                (int(last_parsed.args["x"]), int(last_parsed.args["y"]))
                if "x" in last_parsed.args and "y" in last_parsed.args
                else None
            )
            m_target = REF.search(last_raw_line)
            target_desc = (m_target.group(1) or m_target.group(2) or "") if m_target else ""
            active_app = self.s._current_app_name() if hasattr(self.s, "_current_app_name") else ""
            ver = verify_action_effect(
                before_frame,
                after_frame,
                cmd_verb=last_parsed.verb,
                click_xy=click_xy,
                target_desc=target_desc,
                app_name=active_app,
                user_intent=self.user_text or "",
            )
            verification = ver.to_dict()
            # Push the post-action screenshot immediately BEFORE sending tool result so Realtime
            # sees the true resulting screen before telling the user whether it succeeded.
            if after_frame is not None and after_frame.seq > before_frame.seq:
                try:
                    if await self.backend.send_frame(
                        after_frame,
                        note="Post-action screen: verify expected result before replying.",
                    ):
                        self.metrics.frames_sent += 1
                except Exception:
                    pass
            if ver.outcome in ("selected_only", "no_change"):
                note = (
                    "single click only selected row without activating; use double-click"
                    if ver.suggest_double_click
                    else f"post-action verification: {ver.outcome}"
                )
                self._record_live_outcome(last_raw_line, succeeded=False, note=note)
            else:
                note = "double-click activated item" if last_parsed.verb == "double" else ""
                self._record_live_outcome(last_raw_line, succeeded=True, note=note)
        elif last_raw_line:
            self._record_live_outcome(last_raw_line, succeeded=True)

        resp: dict[str, Any] = {"ok": True, "done": done}
        if verification is not None:
            resp["verification"] = verification
        return resp

    def _record_live_outcome(self, line: str, *, succeeded: bool, note: str = "") -> None:
        if not getattr(self.s, "host_exec", False) or getattr(self.s, "mode", "") in {"dry-run", "guide"}:
            return
        try:
            active_app = self.s._current_app_name() if hasattr(self.s, "_current_app_name") else ""
            if not active_app:
                return
            from ..memory import get_memory_hub

            get_memory_hub(self.s.cfg.data_dir).apps.record_action_outcome(
                active_app,
                line,
                succeeded=succeeded,
                context=note or (self.user_text or "")[:60],
            )
        except Exception:
            pass

    async def tool_check(self, question: str = "") -> dict:
        if self.last_act_t is not None:
            # look at a frame taken after the last action
            await self.s.ring.wait_for(lambda f: f.t > self.last_act_t + 0.15, timeout=1.2)
        frame = self.s.ring.newest()
        if frame is None:
            return {"ok": False, "error": "no screen frame"}
        q = Question(name="check", kind="predicate", instructions=question or "Is the task done?")
        answers = await asyncio.wait_for(self.decider.decide([q], images=[frame]), 8)
        self.metrics.decisions += 1
        p = answers[0].probability if answers else None
        if p is None:
            return {"ok": False, "error": "no answer"}
        return {"ok": True, "answer": "yes" if p >= 0.5 else "no", "probability": round(p, 2)}

    async def tool_say(self, text: str = "") -> dict:
        await self.s.emit("say", text=text[:300])
        return {"ok": True}

    async def tool_task(self, op: str = "status", text: str = "") -> dict:
        s = self.s
        op = (op or "status").strip().lower()
        if op == "steer":
            if not text.strip():
                return {"ok": False, "error": "steer needs text"}
            try:
                res = await s.steer(text)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            if res and not res.get("steered") and res.get("task_id"):
                watcher = asyncio.create_task(self._watch_delegate(res["task_id"]))
                self.tasks.add(watcher)
                watcher.add_done_callback(self.tasks.discard)
            return {
                "ok": True,
                **(res or {}),
                "note": "updated the active task live" if (res and res.get("steered")) else "started a new background task",
            }
        if op == "delegate":
            if not text.strip():
                return {"ok": False, "error": "delegate needs text"}
            # Codex-style seamless steering: if a delegated task is already active,
            # steer it in place instead of failing with "busy".
            if getattr(s, "job", None) and not s.job.done() and hasattr(s, "steer"):
                try:
                    res = await s.steer(text)
                    return {"ok": True, **(res or {}), "note": "steered the active task live with your new instruction"}
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}
            try:
                t = await s.start(text)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            if not t:
                return {"ok": True, "note": "handled"}
            watcher = asyncio.create_task(self._watch_delegate(t["task_id"]))
            self.tasks.add(watcher)
            watcher.add_done_callback(self.tasks.discard)
            return {"ok": True, "task_id": t["task_id"], "state": t["state"], "note": "the visual agent is working; you will get a note when it ends"}
        if op == "add":
            t = s.tasks.add(text)
            await s.publish_tasks()
            return {"ok": True, "task_id": t.id}
        if op == "stop":
            await s.stop()
            return {"ok": True}
        return {"ok": True, "tasks": [s.describe(t) for t in s.tasks.list()][-8:]}

    async def _watch_delegate(self, task_id: int) -> None:
        job = self.s.job
        if job is not None:
            await asyncio.gather(job, return_exceptions=True)
        d = self.s.describe(self.s.tasks.get(task_id))
        note = (d.get("notes") or [""])[-1]
        await self.backend.send_text(f"[VoxPilot note] Delegated task #{task_id} ended ({d['state']}): {note}"[:500])

    # ----------------------------------------------------------------- report
    def summary(self) -> dict[str, Any]:
        m = self.metrics
        mins = max(1e-6, (self.s.clock.now() - m.started_t) / 60)
        return {
            "provider": self.backend.name,
            "frames_sent": m.frames_sent,
            "frames_per_min": round(m.frames_sent / mins, 1),
            "crops_sent": m.crops_sent,
            "audio_s": round(m.audio_s, 1),
            "tool_calls": len(m.tool_calls),
            "usage": json.loads(json.dumps(m.usage.__dict__)),
            "cost_usd": round(m.usage.cost(self.backend.model), 5),
            "resolver": dict(self.resolver.stats),
            "decisions": m.decisions,
            "interrupts": m.interrupts,
            "errors": m.errors[-5:],
        }

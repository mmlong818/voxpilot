"""One app, one task store and at most one acting turn at a time."""

import asyncio
import json
import math
import struct
import sys
import time
import uuid
from contextlib import AsyncExitStack
from dataclasses import asdict, replace
from io import BytesIO

from PIL import Image

from .. import instant
from ..audio.stt import make_stt
from ..brain import BrainConfig
from ..commands import PIXELS
from ..capture.ring import FrameRing
from ..clock import SessionClock
from ..decide import Question, get_decider
from ..providers import get_provider
from ..tasks import TaskStore
from ..elements import ElementStore
from ..types import Frame
from .dispatch import DryRunOnly, SessionBrain, WireGate, WireSink, scripted

HEADER = struct.Struct(">BdI")
MODES = {"dry-run", "background", "drive", "guide"}
MOUSE_SPEEDS = {"deliberate", "balanced", "fast"}
MODEL_SPEEDS = {"default", "fastest"}
KEEP_FOCUS_MODES = {"automatic", "always", "never"}
LIVE_ENGINES = {"auto", "gpt-live-1.2", "gpt-realtime-2.1"}
LIVE_TRANSPORTS = {"auto", "webrtc", "websocket"}
GUIDE_HISTORY = 6  # earlier question/answer pairs a Guide follow-up sees


class NoModel:
    """The planner stand-in for instant commands: they never call a model."""

    name = "instant"
    coordinate_space = PIXELS
    timing = None

    def stream(self, *args, **kwargs):
        raise RuntimeError("instant commands never call a model")


def _point(value):
    """A client-sent {x, y} in global points, or None."""
    if not isinstance(value, dict):
        return None
    x, y = value.get("x"), value.get("y")
    if type(x) not in (int, float) or type(y) not in (int, float) or not (math.isfinite(x) and math.isfinite(y)):
        return None
    return {"x": float(x), "y": float(y)}


class Session:
    def __init__(self, cfg, ws=None, *, host_exec: bool = False, task_ids=None):
        self.ws = ws
        self.local = ws is None
        self.host_exec = bool(host_exec)
        self.cfg = cfg
        self.id = "s_" + uuid.uuid4().hex
        self.clock = SessionClock()
        self.ring = FrameRing(cfg.ring_size)
        self._task_ids = task_ids
        self.tasks = TaskStore(next_id=task_ids)
        self.owner = False
        self.owner_proof = None
        self.mode = "dry-run"
        self.modes = {"dry-run"}
        self.consent = False
        self.serial = 0
        self.pending = {}
        self.audio = bytearray()
        self.job = None
        self.active_brain = None
        self.current = None
        self.stopping = False
        self.stopped = set()
        self.state = {}
        self.held = set()
        self.status = "Listening"
        self.fresh_after = None
        self.capture = None
        self.transcription = None
        self.display = 0
        self.live = None
        # Set from session.create: the app the client aims input at, if any.
        self.target_app = None
        # What the client's frames show: "screen" (the whole display, the
        # default) or "app" (Private mode: only target_app's windows, masked
        # and cropped). The pointer lane needs "app": it never sees the whole
        # display.
        self.capture_mode = "screen"
        self.confirmations = getattr(cfg, "confirmations", True)
        self.custom_instructions = ""
        self.mouse_speed = "balanced"
        self.model_speed = "default"
        self.keep_focus = "automatic"
        self.allowed_app = ""
        self.privacy_mask_passwords = True
        self.privacy_masked_apps = ""
        self.smart_vad = True
        self.live_engine = "auto"
        self.live_transport = "auto"
        self.save_recordings = True
        self.target_display = int(getattr(cfg, "display", 0) or 0)  # 0 = auto follow active screen, 1..N = pinned display
        self._webrtc_resolver = None
        self._webrtc_refs: dict = {}
        self._workspace = None
        self._active_task_recorder = None
        self.last_task_steps: tuple[str, list[str]] | None = None
        self.last_error = None
        self.capabilities = set()
        self.acted = []  # (t, verb, line) for every acknowledged mutating command
        self.media_seq = 0
        self.frame_guard = None  # optional per-frame privacy check (privacy.FrameGuard)
        self.ax_windows = []  # target window rects from the last ax.result, frame px
        self.ax_frame = None  # [w, h] of the frame those rects belong to
        self.elements = ElementStore()  # accessibility element tables (ax.elements)
        self.guide_history = []  # Guide mode: (question, what was said and shown), oldest first
        self.guard_refresh = None
        self.guard_stopped = False
        self.displays = {}  # display id -> session.create display info (origin, size in points)
        self.last_scroll = None  # (brain clock, dx, dy) of the last scroll that ran: "again"
        self.request_pointer = None  # {x, y} global points sent with the current request
        self.telemetry = None  # also set by the bench for planner runs
        self.input_monitor = None
        self.recorder = None
        self._loop = None
        self._task_started_mono = 0.0
        self._takeover_notified_at = 0.0
        self.input_revision = 0
        self._active_input_revision = 0
        self._scheduler_task = None
        self._active_schedule_id = None
        self._live_reconnect_task = None
        self._live_reconnect_provider: str | None = None
        self._live_pending_texts: list[str] = []
        if getattr(cfg, "log_sessions", False):
            from ..telemetry import Telemetry

            self.telemetry = Telemetry(cfg.runs_dir, self.clock, session_id=self.id)

    async def emit(self, kind, **data):
        if self.ws is not None:
            await self.ws.send(
                json.dumps(
                    dict(
                        type=kind,
                        id="evt_" + uuid.uuid4().hex,
                        session=self.id,
                        ts=self.clock.now(),
                        data=data,
                    ),
                    allow_nan=False,
                )
            )

    async def emit_media(self, kind, payload):
        """Binary frame to the client (kind 3 = agent voice, PCM16 24 kHz)."""
        if self.ws is not None and payload:
            self.media_seq += 1
            await self.ws.send(HEADER.pack(kind, self.clock.now(), self.media_seq) + payload)

    async def label(self, value):
        if value in ("Paused", "Listening"):
            self.held.clear()
        if value != self.status:
            self.status = value
            await self.emit("computer.label.updated", label=value)

    async def request(self, key, kind, timeout, **data):
        future = self.pending[key] = asyncio.get_running_loop().create_future()
        try:
            await self.emit(kind, **data)
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            return None
        finally:
            self.pending.pop(key, None)

    def resolve(self, key, value):
        future = self.pending.get(key)
        if future and not future.done():
            future.set_result(value)

    def validate_mode(self, mode):
        if mode not in MODES or mode not in self.modes:
            raise ValueError("mode unavailable on this client")
        if mode == "drive" and not self.consent:
            raise ValueError("drive requires explicit app consent")

    def scripted_ok(self, mode):
        """May a scripted model (fake:) send input in `mode`? Dry-run and
        Guide always (Guide never sends input). Otherwise only background
        mode for a client that limits capture and input to one declared app
        (`target_app`, e.g. FixtureApp in tests and benches): events then go
        to that app's pid and nowhere else."""
        return mode in ("dry-run", "guide") or (mode == "background" and bool(self.target_app) and not self.local)

    def apply_preferences(self, data):
        """Validate and apply Skydive-style session preferences."""
        if "custom_instructions" in data:
            val = data["custom_instructions"]
            if val is None:
                self.custom_instructions = ""
            elif isinstance(val, str):
                self.custom_instructions = val.strip()[:2000]
            else:
                raise ValueError("invalid custom_instructions")
        if "mouse_speed" in data:
            val = data["mouse_speed"]
            if val not in MOUSE_SPEEDS:
                raise ValueError("invalid mouse_speed")
            self.mouse_speed = val
        if "model_speed" in data:
            val = data["model_speed"]
            if val not in MODEL_SPEEDS:
                raise ValueError("invalid model_speed")
            self.model_speed = val
        if "keep_focus" in data:
            val = data["keep_focus"]
            if val not in KEEP_FOCUS_MODES:
                raise ValueError("invalid keep_focus")
            self.keep_focus = val
        if "confirmations" in data:
            if not isinstance(data["confirmations"], bool):
                raise ValueError("invalid confirmations")
            self.confirmations = data["confirmations"]
        if "allowed_app" in data:
            val = data["allowed_app"]
            if val is None:
                self.allowed_app = ""
            elif isinstance(val, str):
                cleaned = val.strip()[:120]
                if cleaned and not cleaned.isprintable():
                    raise ValueError("invalid allowed_app")
                self.allowed_app = cleaned
            else:
                raise ValueError("invalid allowed_app")
        if "privacy_mask_passwords" in data:
            if not isinstance(data["privacy_mask_passwords"], bool):
                raise ValueError("invalid privacy_mask_passwords")
            self.privacy_mask_passwords = data["privacy_mask_passwords"]
        if "privacy_masked_apps" in data:
            val = data["privacy_masked_apps"]
            if val is None:
                self.privacy_masked_apps = ""
            elif isinstance(val, str):
                cleaned = val.strip()[:400]
                if cleaned and not cleaned.isprintable():
                    raise ValueError("invalid privacy_masked_apps")
                self.privacy_masked_apps = cleaned
            else:
                raise ValueError("invalid privacy_masked_apps")
        if "smart_vad" in data:
            if not isinstance(data["smart_vad"], bool):
                raise ValueError("invalid smart_vad")
            self.smart_vad = data["smart_vad"]
            if self.live is not None:
                self.live.smart_vad = self.smart_vad
        if "live_engine" in data:
            val = data["live_engine"]
            if val not in LIVE_ENGINES:
                raise ValueError("invalid live_engine")
            self.live_engine = val
        if "live_transport" in data:
            val = data["live_transport"]
            if val not in LIVE_TRANSPORTS:
                raise ValueError("invalid live_transport")
            self.live_transport = val
        if "save_recordings" in data:
            if not isinstance(data["save_recordings"], bool):
                raise ValueError("invalid save_recordings")
            self.save_recordings = data["save_recordings"]
        if "target_display" in data:
            val = data["target_display"]
            if type(val) is not int or not 0 <= val <= 16:
                raise ValueError("invalid target_display")
            self.target_display = val
            if self.capture is not None and hasattr(self.capture, "refresh_display_now"):
                try:
                    self.capture.refresh_display_now()
                except Exception:
                    pass
        if "mode" in data:
            next_mode = data["mode"]
            if next_mode != self.mode:
                self.idle()
                self.validate_mode(next_mode)
                self.mode = next_mode

    def preferences_dict(self):
        return {
            "mode": self.mode,
            "custom_instructions": self.custom_instructions,
            "mouse_speed": self.mouse_speed,
            "model_speed": self.model_speed,
            "keep_focus": self.keep_focus,
            "confirmations": self.confirmations,
            "allowed_app": self.allowed_app,
            "privacy_mask_passwords": self.privacy_mask_passwords,
            "privacy_masked_apps": self.privacy_masked_apps,
            "smart_vad": self.smart_vad,
            "live_engine": self.live_engine,
            "live_transport": self.live_transport,
            "save_recordings": self.save_recordings,
            "target_display": self.target_display,
        }

    async def reset_memory(self):
        """Clear session conversation history, tasks, notes, and scroll memory."""
        await self.stop(notify=False)
        self.guide_history.clear()
        self.acted.clear()
        self.stopped.clear()
        self.last_scroll = None
        old_tasks = self.tasks
        self.tasks = TaskStore(next_id=self._task_ids)
        old_tasks.close()
        await self.emit("session.memory.reset", ok=True)
        await self.label("Listening")

    async def create(self, data):
        modes = data.get("modes", [])
        displays = data.get("displays", [])
        if not isinstance(modes, list) or not isinstance(displays, list):
            raise ValueError("invalid session capabilities")
        if displays and (type(displays[0]["id"]) is not int or not 0 <= displays[0]["id"] <= 0xFFFFFFFF):
            raise ValueError("invalid display")
        self.modes = MODES.intersection(modes) | {"dry-run"}
        self.consent = data.get("drive_consent") is True
        self.mode = data.get("mode", "dry-run")
        self.validate_mode(self.mode)
        if data.get("displays"):
            self.display = data["displays"][0]["id"]
        self.displays = {
            d["id"]: d for d in displays if isinstance(d, dict) and type(d.get("id")) is int
        }
        self.capabilities = {c for c in data.get("capabilities", []) if isinstance(c, str)}
        target = data.get("target_app")
        if target is not None and not (isinstance(target, str) and len(target) <= 256 and target.isprintable()):
            raise ValueError("invalid target_app")
        self.target_app = target if isinstance(target, str) and target.strip() else None
        capture = data.get("capture")
        if capture is not None and capture not in ("screen", "app"):
            raise ValueError("invalid capture")
        # Clients from before capture modes limited capture to the target app.
        # ("app" without a target app: the client captures nothing.)
        self.capture_mode = capture or ("app" if self.target_app else "screen")
        if data.get("confirmations") is False:
            self.confirmations = False
        self.apply_preferences({
            k: v
            for k, v in data.items()
            if k in (
                "custom_instructions",
                "mouse_speed",
                "model_speed",
                "keep_focus",
                "allowed_app",
                "privacy_mask_passwords",
                "privacy_masked_apps",
                "smart_vad",
                "live_engine",
                "live_transport",
                "save_recordings",
                "target_display",
            )
        })
        self._loop = asyncio.get_running_loop()
        if self.host_exec:
            try:
                from ..app_catalog import get_app_catalog
                from ..memory import get_memory_hub

                get_app_catalog(self.cfg.data_dir)
                hub = get_memory_hub(self.cfg.data_dir)
                hub.atlas.refresh_displays_only()
            except Exception:
                pass
            self._warm_provider_pool()
            if self.capture is None:
                self._start_host_capture()
            if self.input_monitor is None and sys.platform == "win32":
                self._start_host_monitor()
            if self._scheduler_task is None:
                self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        await self.emit(
            "session.created",
            session=self.id,
            brain="freefall/0.2",
            provider=self.cfg.provider,
            decider=self.cfg.decider,
            preferences=self.preferences_dict(),
            **({"owner_proof": self.owner_proof} if self.owner_proof else {}),
        )
        await self.emit("computer.label.updated", label=self.status)

    def _warm_provider_pool(self):
        """Skydive-style connection preheating: warm TCP + TLS to OpenAI/provider origin in background."""
        try:
            vendor = (self.cfg.provider or "").partition(":")[0].strip().lower()
            if vendor in ("fake", ""):
                return
            if not self._spec_has_key(self.cfg.provider):
                return
            base = self.cfg.base_url(vendor)
            if not base:
                return
            from ..providers import _http

            asyncio.create_task(_http.warm(base))
        except Exception:
            pass

    def _host_mask_provider(self, img, display):
        from ..privacy import collect_windows_sensitive_rects, parse_masked_apps

        return collect_windows_sensitive_rects(
            display,
            img.width,
            img.height,
            mask_passwords=self.privacy_mask_passwords,
            masked_apps=parse_masked_apps(self.privacy_masked_apps),
        )

    def _resolve_host_display(self, fg_window: dict | None = None):
        from ..capture.displays import pick_active_display

        fg_rect = fg_window.get("rect") if isinstance(fg_window, dict) and not fg_window.get("is_self") else None
        idx = int(self.target_display or 0)
        return pick_active_display(idx, fg_rect=fg_rect)

    def _start_host_capture(self):
        try:
            from ..capture.backends import make_backend
            from ..capture.capturer import Capturer
            from ..capture.gate import ChangeGate

            initial_display = self._resolve_host_display()
            self.capture = Capturer(
                make_backend("auto", self.cfg.exclude_bundle_ids),
                initial_display,
                self.clock,
                self.ring,
                fps=self.cfg.fps,
                max_edge=self.cfg.max_edge,
                jpeg_quality=self.cfg.jpeg_quality,
                gate=ChangeGate(self.cfg.change_threshold, self.cfg.heartbeat_s),
                mask_provider=self._host_mask_provider,
                display_resolver=self._resolve_host_display,
                adaptive_resolution=True,
            ).start()
        except Exception as exc:
            self.last_error = f"host capture unavailable: {type(exc).__name__}: {exc}"[:300]

    def _grab_host_region(self, frame, box: tuple[int, int, int, int]):
        """Grab a native 1:1 full-DPI sub-region for `inspect` while enforcing privacy masks."""
        if not self.capture or frame is None or getattr(frame, "display", None) is None:
            return None
        backend = getattr(self.capture, "backend", None)
        grab_region = getattr(backend, "grab_region", None)
        if grab_region is None:
            return None
        from ..act.mapping import Mapping
        from ..privacy import mask_image_rects

        display = frame.display
        mapping = Mapping.for_frame(frame)
        gx0, gy0 = mapping.to_global(box[0], box[1])
        gx1, gy1 = mapping.to_global(box[2], box[3])
        left = int(math.floor(gx0))
        top = int(math.floor(gy0))
        width = max(1, int(math.ceil(gx1 - left)))
        height = max(1, int(math.ceil(gy1 - top)))
        img = grab_region(display, left, top, width, height)
        if img is None:
            return None
        dx0 = int(display.x)
        dy0 = int(display.y)
        dx1 = dx0 + int(display.width_pt)
        dy1 = dy0 + int(display.height_pt)
        clamped_x0 = max(dx0, min(dx1 - 1, left))
        clamped_y0 = max(dy0, min(dy1 - 1, top))
        clamped_x1 = max(clamped_x0 + 1, min(dx1, left + width))
        clamped_y1 = max(clamped_y0 + 1, min(dy1, top + height))
        span_w = max(1, clamped_x1 - clamped_x0)
        span_h = max(1, clamped_y1 - clamped_y0)

        mask_provider = getattr(self.capture, "mask_provider", None) or self._host_mask_provider
        if mask_provider is not None:
            class _Dims:
                def __init__(self, w: int, h: int) -> None:
                    self.width = w
                    self.height = h

            dw = max(1, int(display.width_pt))
            dh = max(1, int(display.height_pt))
            try:
                full_rects = mask_provider(_Dims(dw, dh), display) or []
            except Exception:
                full_rects = []
            if full_rects:
                sx = img.width / span_w
                sy = img.height / span_h
                rel_x0 = clamped_x0 - dx0
                rel_y0 = clamped_y0 - dy0
                local_rects = []
                for rx, ry, rw, rh in full_rects:
                    lx = int(round((rx - rel_x0) * sx))
                    ly = int(round((ry - rel_y0) * sy))
                    lw = int(round(rw * sx))
                    lh = int(round(rh * sy))
                    if lx + lw > 0 and ly + lh > 0 and lx < img.width and ly < img.height:
                        local_rects.append((lx, ly, lw, lh))
                if local_rects:
                    img = mask_image_rects(img, local_rects)
        return img

    def _ensure_recorder(self):
        if self.recorder is not None:
            return self.recorder
        from ..recorder import DemoRecorder

        def _map_coord(gx: int, gy: int) -> tuple[int, int] | None:
            frame = self.ring.newest()
            if frame is not None and frame.display is not None:
                try:
                    from ..act.mapping import Mapping

                    pt = Mapping.for_frame(frame).to_shot(gx, gy)
                    if pt is not None:
                        return int(pt[0]), int(pt[1])
                except Exception:
                    pass
            return gx, gy

        def _inspect_control(gx: int, gy: int) -> dict | None:
            if sys.platform != "win32":
                return None
            try:
                from ..act.ax import element_at_point

                el = element_at_point(gx, gy)
                if el is not None:
                    return {"role": getattr(el, "role", ""), "label": el.label()}
            except Exception:
                pass
            return None

        def _on_demo_change(st: dict) -> None:
            self._schedule_host_coro(self.emit("demo.state", **st))

        self.recorder = DemoRecorder(
            app_resolver=self._current_app_name,
            coord_mapper=_map_coord,
            control_inspector=_inspect_control,
            on_change=_on_demo_change,
        )
        return self.recorder

    def _on_host_raw_input(self, payload: dict) -> None:
        rec = self.recorder
        if rec is None or not rec.active:
            return
        try:
            rec.feed_event(
                str(payload.get("kind") or ""),
                vk=payload.get("vk"),
                x=payload.get("x"),
                y=payload.get("y"),
                delta=int(payload.get("delta") or 0),
            )
        except Exception:
            pass

    def _start_host_monitor(self):
        try:
            from ..act.interrupt import UserInputMonitor
            from ..safety.killswitch import KillSwitch

            mon = UserInputMonitor(
                KillSwitch(),
                on_user_input=self._on_host_user_input,
                on_kill=self._on_host_kill,
                on_raw_event=self._on_host_raw_input,
            )
            mon.start()
            if mon.error:
                self.last_error = f"host input monitor unavailable: {mon.error}"[:300]
            else:
                self.input_monitor = mon
        except Exception as exc:
            self.last_error = f"host input monitor unavailable: {type(exc).__name__}: {exc}"[:300]

    def _schedule_host_coro(self, coro) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            coro.close()
            return
        try:
            loop.call_soon_threadsafe(asyncio.create_task, coro)
        except RuntimeError:
            coro.close()

    def _on_host_user_input(self, kind: str) -> None:
        """Windows User-Always-Wins takeover: physical click, scroll, drag, or key yields control."""
        if kind not in {"mouse_down", "key_down", "scroll", "mouse_drag"}:
            return
        if self.stopping or not (self.job and not self.job.done()):
            return
        now = time.monotonic()
        if now - self._task_started_mono < 0.65:
            return
        self.input_revision += 1
        if now - self._takeover_notified_at < 1.0:
            return
        self._takeover_notified_at = now
        self._schedule_host_coro(self._handle_user_takeover())

    def _on_host_kill(self) -> None:
        """Global Esc x2 emergency stop even when VoxPilot window is not focused."""
        self.input_revision += 1
        self._schedule_host_coro(self._handle_global_kill())

    async def _handle_user_takeover(self) -> None:
        if self.stopping or not (self.job and not self.job.done()):
            return
        await self.stop()
        await self.emit("say", text="检测到你正在操作键盘或鼠标，VoxPilot 已自动让路暂停。")

    async def _handle_global_kill(self) -> None:
        await self.stop()
        await self.live_stop()
        await self.emit("say", text="检测到全局双击 Esc，已立即急停。")

    def media(self, msg):
        kind, ts, seq = HEADER.unpack_from(msg)
        if not math.isfinite(ts) or ts < 0:
            raise ValueError('invalid timestamp')
        payload = msg[HEADER.size :]
        if kind == 2 and self.live is not None:
            if len(payload) % 2:
                raise ValueError("invalid PCM16")
            self.live.feed_audio(payload)
            return
        if kind == 2:
            if len(payload) % 2 or len(self.audio) + len(payload) > 24000 * 2 * 120:
                self.audio.clear()
                raise ValueError("invalid or oversized PCM16")
            self.audio.extend(payload)
            return
        if kind != 1 or (self.ring.newest() and seq <= self.ring.seq):
            raise ValueError("invalid frame kind or sequence")
        try:
            image = Image.open(BytesIO(payload), formats=["JPEG"])
        except Image.DecompressionBombError as exc:
            raise ValueError("frame too large") from exc
        with image as im:
            if im.width * im.height > 16000000:
                raise ValueError("frame too large")
            im.load()
            w, h = im.size
        if self.frame_guard is not None and not self.frame_guard(payload):
            # Dropped before the ring, so no model ever sees it. A tripped
            # guard ends Live and any task at once; a frame of a new size
            # (the capture region changed) needs fresh window rects.
            g = self.frame_guard
            work = None
            if g.tripped and not self.guard_stopped:
                self.guard_stopped = True
                work = self.stop_for_guard()
            elif not g.tripped and g.unknown and (self.guard_refresh is None or self.guard_refresh.done()):
                work = self.refresh_guard()
            if work is not None:
                try:
                    self.guard_refresh = asyncio.get_running_loop().create_task(work)
                except RuntimeError:
                    work.close()  # no event loop (unit tests)
            return
        prev = self.ring.newest()
        self.ring.push(
            Frame(
                payload,
                w,
                h,
                self.clock.now(),
                changed=not prev or prev.jpeg != payload,
                meta={"client_ts": ts, "display": self.display},
            ),
            seq=seq,
        )

    def guard_tripped(self):
        return self.frame_guard is not None and bool(self.frame_guard.tripped)

    async def listen(self, pcm):
        try:
            from ..audio.stt import clean_transcript

            text = await make_stt(self.cfg.stt, self.cfg).transcribe(pcm, 24000)
            cleaned = clean_transcript(text)
            if cleaned and not self.guard_tripped():
                await self.emit("live.transcript", role="user", text=cleaned, final=True)
                await self.start(cleaned)
            elif not cleaned:
                await self.emit("say", text="没听清刚才的话，请再说一次或直接输入文字。")
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:300]  # local only, for logs and benches
            msg = str(exc)
            if "no API key for STT" in msg:
                friendly = "语音转文字需要配置 OpenAI 或 Gemini 密钥（右键右下角托盘图标 → 打开设置即可填写）。"
            else:
                friendly = "Cannot transcribe or start task"
            await self.emit("error", code="audio", message=friendly)

    async def receive(self, msg):
        if isinstance(msg, bytes):
            self.media(msg)
            return
        event = json.loads(msg)
        d = event["data"]
        if not isinstance(d, dict):
            raise ValueError("invalid event data")
        match event["type"]:
            case "media.frame.meta":
                if type(d["seq"]) is not int or ("display" in d and (
                    type(d["display"]) is not int or not 0 <= d["display"] <= 0xFFFFFFFF
                )):
                    raise ValueError("invalid frame metadata")
                for f in self.ring.latest(self.cfg.ring_size):
                    if f.seq == d["seq"]:
                        f.meta.update(
                            {
                                k: d[k]
                                for k in ("display", "scale", "changed_rect", "region", "windows")
                                if k in d
                            }
                        )
            case "input.audio.end":
                if (
                    not self.audio
                    or self.transcription
                    and not self.transcription.done()
                ):
                    raise ValueError("missing audio or busy")
                # Where a spoken "click" lands: the pointer when the talk keys
                # were released (instant commands).
                self.request_pointer = _point(d.get("pointer"))
                self.transcription = asyncio.create_task(self.listen(bytes(self.audio)))
                self.audio.clear()
            case "input.text.append":
                self.request_pointer = _point(d.get("pointer"))
                text = d["text"]
                reconnecting = (
                    self.live is None
                    and self._live_reconnect_task is not None
                    and not self._live_reconnect_task.done()
                )
                if self.live is not None or reconnecting:
                    cleaned_stop = text.strip().rstrip(" .!。！？").lower()
                    if cleaned_stop in {"停", "停止", "停下", "别动", "暂停", "stop", "cancel", "halt"}:
                        self._cancel_live_reconnect()
                        await self.stop()
                        await self.live_stop()
                        if self.host_exec:
                            await self.emit("say", text="已立即停止当前操作。")
                    elif not text.strip():
                        raise ValueError("empty task")
                    elif reconnecting:
                        cleaned_txt = text.strip()[:400]
                        if len(self._live_pending_texts) < 5:
                            self._live_pending_texts.append(cleaned_txt)
                        await self.emit(
                            "say",
                            text="实时语音正在自动重连，已记住这条指令，连上后立即执行…",
                        )
                    else:
                        intent = instant.match(text, last_scroll=self.last_scroll, now=self.clock.now())
                        if intent is not None and not (self.job and not self.job.done()):
                            self.start_instant(text, intent)
                        else:
                            await self.emit("live.transcript", role="user", text=text.strip()[:400], final=True)
                            await self.live.backend.send_text(text.strip())
                else:
                    if (
                        self.host_exec
                        and self.job
                        and not self.job.done()
                        and self.active_brain is not None
                    ):
                        await self.steer(text)
                    else:
                        await self.start(text)
            case "client.state":
                held = d.get("held", [])
                if not isinstance(held, list) or not all(isinstance(k, str) for k in held):
                    raise ValueError("invalid held keys")
                self.state.update(d)
                if "drive_consent" in d:
                    self.consent = d["drive_consent"] is True
                    if not self.consent and self.mode == "drive":
                        await self.stop()
                        self.mode = "dry-run"
            case "computer.command.results":
                for r in d["results"]:
                    if r["cmd_id"] == getattr(self, "cmd_id", None):
                        self.resolve(r["cmd_id"], r)
            case "confirm.reply":
                if d["confirm_id"] != getattr(self, "cmd_id", None):
                    self.resolve(d["confirm_id"], d["approved"] is True)
            case "computer.input.nack":
                self._cancel_live_reconnect()
                await self.stop()
                if d.get("scope") == "escape":
                    await self.live_stop()  # Esc twice ends the live session too
            case "live.start":
                await self.live_start(d.get("provider"))
            case "live.stop":
                await self.live_stop()
            case "session.preferences":
                self.apply_preferences(d)
                await self.emit("session.preferences.updated", **self.preferences_dict())
            case "session.reset_memory":
                await self.reset_memory()
            case "ax.result":
                self.resolve(d["query_id"], d)
            case "ax.elements":
                # Only from a client bound to one target app: its tables hold
                # that app's elements and nothing else (PROTOCOL.md).
                if not self.target_app or self.local:
                    raise ValueError("element tables need a client with a target app")
                self.elements.receive(d)
                if isinstance(d.get("elements"), list) and d["elements"]:
                    try:
                        from ..memory import get_memory_hub

                        fr = d.get("frame") if isinstance(d.get("frame"), list) and len(d["frame"]) >= 2 else [0, 0]
                        get_memory_hub(self.cfg.data_dir).apps.record_elements(
                            self.target_app, d["elements"], int(fr[0] or 0), int(fr[1] or 0)
                        )
                    except Exception:
                        pass
            case "task.activate" | "task.dismiss" | "task.finish":
                key = int(d["task_id"])
                if not self.tasks.get(key):
                    raise ValueError("unknown task")
                if self.current == key or (
                    event["type"] == "task.activate"
                    and self.job
                    and not self.job.done()
                ):
                    await self.stop()
                if event["type"] == "task.activate":
                    await self.start(self.tasks.get(key).title, key=key)
                else:
                    self.tasks.done(key)
                    if event["type"] == "task.dismiss":
                        self.stopped.add(key)
                    else:
                        self.stopped.discard(key)
                    await self.publish_tasks()
            case "routine.list":
                await self.publish_routines()
            case "routine.save":
                from ..routines import RoutineStore

                store = RoutineStore.in_data_dir(self.cfg.data_dir)
                if d.get("from_last"):
                    if not self.last_task_steps:
                        raise ValueError("尚无最近成功任务可保存为快捷剧本")
                    last_title, last_steps = self.last_task_steps
                    name = str(d.get("name") or last_title).strip()[:80]
                    triggers = d.get("triggers") or [name]
                    store.save(name, triggers, last_steps)
                else:
                    name = str(d.get("name") or "").strip()
                    triggers = d.get("triggers") or ([name] if name else [])
                    steps = d.get("steps") or []
                    store.save(name, triggers, steps)
                await self.publish_routines()
            case "routine.delete":
                from ..routines import RoutineStore

                RoutineStore.in_data_dir(self.cfg.data_dir).delete(str(d.get("name") or ""))
                await self.publish_routines()
            case "memory.get":
                await self.publish_memory()
            case "memory.refresh":
                from ..memory import get_memory_hub

                hub = get_memory_hub(self.cfg.data_dir)
                await asyncio.to_thread(hub.refresh_environment_sync)
                await self.publish_memory()
            case "memory.forget":
                from ..memory import get_memory_hub

                hub = get_memory_hub(self.cfg.data_dir)
                target_name = str(d.get("app") or "").strip() or None
                clear_all = bool(d.get("all"))
                hub.apps.forget(target_name, clear_all=clear_all)
                hub.habits.forget(target_name, clear_all=clear_all)
                await self.publish_memory()
            case "demo.start":
                rec = self._ensure_recorder()
                st = rec.start(name=str(d.get("name") or ""))
                await self.emit("demo.state", **st)
                await self.emit(
                    "say",
                    text="已开始「我做一遍你看」示范录制：你现在正常操作目标软件，完成后点悬浮条上的「完成保存」即可（打字内容和密码绝不记录）。",
                )
            case "demo.stop":
                rec = self._ensure_recorder()
                st = rec.stop_and_commit(
                    data_dir=self.cfg.data_dir,
                    name=str(d.get("name") or ""),
                    save_routine=bool(d.get("save_routine", True)),
                )
                await self.emit("demo.state", **st)
                await self.publish_routines()
                await self.publish_memory()
                if st["steps_count"] > 0:
                    saved_note = f"，并存为快捷剧本「{st['saved_routine']}」" if st.get("saved_routine") else ""
                    await self.emit(
                        "say",
                        text=f"✓ 已学会你的示范操作（共 {st['steps_count']} 步，已写入应用经验记忆{saved_note}）。",
                    )
                else:
                    await self.emit("say", text="已结束示范录制（未捕捉到软件操作步骤）。")
            case "demo.cancel":
                rec = self._ensure_recorder()
                st = rec.cancel()
                await self.emit("demo.state", **st)
                await self.emit("say", text="已取消本次示范录制。")
            case "schedule.list":
                await self.publish_schedules()
            case "schedule.save":
                from ..scheduler import ScheduleStore

                ScheduleStore.in_data_dir(self.cfg.data_dir).save(d)
                await self.publish_schedules()
            case "schedule.toggle":
                from ..scheduler import ScheduleStore

                ScheduleStore.in_data_dir(self.cfg.data_dir).toggle(
                    str(d.get("id") or ""),
                    enabled=d.get("enabled") if "enabled" in d else None,
                )
                await self.publish_schedules()
            case "schedule.delete":
                from ..scheduler import ScheduleStore

                ScheduleStore.in_data_dir(self.cfg.data_dir).delete(str(d.get("id") or ""))
                await self.publish_schedules()
            case "schedule.run_now":
                from ..scheduler import ScheduleStore

                job = ScheduleStore.in_data_dir(self.cfg.data_dir).get(str(d.get("id") or ""))
                if job is None:
                    raise ValueError("未找到该定时任务")
                await self._run_scheduled_job(job, manual=True)
            case "workspace.get":
                await self.publish_workspace()
            case "workspace.file.write":
                ws_store = self._workspace_store()
                ws_store.write_file(
                    str(d.get("path") or ""),
                    str(d.get("content") or ""),
                    task_id=str(d.get("task_id") or "global"),
                )
                await self.publish_workspace()
            case "workspace.file.delete":
                self._workspace_store().delete_file(str(d.get("path") or ""))
                await self.publish_workspace()
            case "recording.delete":
                self._workspace_store().delete_recording(str(d.get("id") or ""), remove_files=True)
                await self.publish_workspace()
            case "live.webrtc.offer":
                await self.handle_webrtc_offer(d)
            case "live.tool.call":
                await self.handle_live_tool_call(d)
            case _:
                raise ValueError("unknown event")

    def _workspace_store(self):
        if self._workspace is None:
            from ..workspace import EncryptedTaskWorkspace

            self._workspace = EncryptedTaskWorkspace.in_data_dir(self.cfg.data_dir)
        return self._workspace

    async def publish_workspace(self):
        from ..session_recorder import default_recordings_dir

        snap = self._workspace_store().snapshot()
        snap["recordings_dir"] = str(default_recordings_dir())
        await self.emit("workspace.updated", **snap)

    async def handle_webrtc_offer(self, data: dict) -> None:
        from ..live.agent import LIVE_PROMPT
        from ..live.webrtc import exchange_webrtc_sdp
        from ..redact import redact

        offer_id = str(data.get("offer_id") or "").strip()
        sdp = str(data.get("sdp") or "")
        provider = data.get("provider")
        if not offer_id or not sdp:
            raise ValueError("missing offer_id or sdp")
        instructions = LIVE_PROMPT
        if self.custom_instructions:
            instructions += "\n\nUser standing preferences: " + self.custom_instructions
        if self.host_exec:
            try:
                from ..app_catalog import get_app_catalog

                cat = get_app_catalog(self.cfg.data_dir).prompt_summary()
                if cat:
                    instructions += "\n\n" + cat
            except Exception:
                pass
            self_hint = self._self_window_exclusion_hint(self.ring.newest())
            if self_hint:
                instructions += "\n\n" + self_hint
        chosen = self._pick_live_provider(provider)
        try:
            ans = await exchange_webrtc_sdp(
                sdp_offer=sdp,
                cfg=self.cfg,
                model_spec=chosen,
                instructions=instructions,
                silence_ms=self.cfg.live_silence_ms,
            )
            await self.emit(
                "live.webrtc.answer",
                offer_id=offer_id,
                ok=True,
                sdp=ans.sdp,
                model=ans.model,
                fallback_reason=ans.fallback_reason,
            )
        except Exception as exc:
            await self.emit(
                "live.webrtc.answer",
                offer_id=offer_id,
                ok=False,
                error=redact(str(exc))[:220],
            )

    def _ensure_webrtc_resolver(self):
        if self._webrtc_resolver is None:
            self._webrtc_resolver = self._build_live_resolver()
        return self._webrtc_resolver

    async def handle_live_tool_call(self, data: dict) -> None:
        """Execute a Live tool call bridged from WebRTC DataChannel through our SafetyGate + Resolver."""
        call_id = str(data.get("call_id") or "").strip()
        name = str(data.get("name") or "").strip()
        args = data.get("args") if isinstance(data.get("args"), dict) else {}
        if not call_id or not name:
            raise ValueError("missing call_id or name")
        try:
            if name == "say":
                text = str(args.get("text") or "").strip()
                if text:
                    await self.emit("say", text=text[:400])
                result: dict = {"ok": True}
            elif name == "find":
                target_desc = str(args.get("target") or "").strip()
                if not target_desc:
                    result = {"ok": False, "error": "missing target"}
                else:
                    if self.capture is not None and hasattr(self.capture, "refresh_display_now"):
                        await asyncio.to_thread(self.capture.refresh_display_now)
                    resolver = self._ensure_webrtc_resolver()
                    found = await resolver.find(target_desc, wait_s=0.6)
                    if found is None:
                        result = {"ok": True, "found": False, "target": target_desc}
                    else:
                        ref_key = f"t{len(self._webrtc_refs) + 1}"
                        self._webrtc_refs[ref_key] = found
                        frame = self.ring.newest()
                        params = {"x": found.x - 14, "y": found.y - 14, "w": 28, "h": 28}
                        if frame is not None:
                            params["frame_w"] = int(frame.width)
                            params["frame_h"] = int(frame.height)
                        await self.emit("ink.draw", shape="circle", params=params, color="#4285ff", ttl_ms=900)
                        result = {"ok": True, "found": True, "ref": ref_key, "label": found.label, "via": found.via}
            elif name == "act":
                from ..commands import Command, parse_line
                from ..live.agent import REF

                raw_lines = [str(x).strip() for x in (args.get("lines") or []) if isinstance(x, str) and x.strip()]
                if any(REF.search(ln) for ln in raw_lines[:12]):
                    if self.capture is not None and hasattr(self.capture, "refresh_display_now"):
                        await asyncio.to_thread(self.capture.refresh_display_now)
                resolver = self._ensure_webrtc_resolver()
                resolved_lines: list[str] = []
                frame = self.ring.newest()
                fw = frame.width if frame else None
                fh = frame.height if frame else None
                for ln in raw_lines[:12]:
                    low_head = ln.lstrip().lower()
                    is_scroll = low_head.startswith("scroll")
                    resolved_refs = 0
                    while resolved_refs < 4:
                        m = REF.search(ln)
                        if not m:
                            break
                        resolved_refs += 1
                        desc = m.group(1) or m.group(2)
                        if desc:
                            found = await resolver.find(desc)
                            if found is None:
                                if is_scroll:
                                    ln = ln[: m.start()] + f"{(fw // 2) if fw else 640} {(fh // 2) if fh else 360}" + ln[m.end():]
                                else:
                                    raise ValueError(f"could not find {desc!r} on screen")
                            else:
                                ref_key = f"t{len(self._webrtc_refs) + 1}"
                                self._webrtc_refs[ref_key] = found
                                ln = ln[: m.start()] + f"{found.x} {found.y}" + ln[m.end():]
                        else:
                            found = self._webrtc_refs.get(m.group(3))
                            if found is None:
                                if is_scroll:
                                    ln = ln[: m.start()] + f"{(fw // 2) if fw else 640} {(fh // 2) if fh else 360}" + ln[m.end():]
                                else:
                                    raise ValueError(f"unknown ref {m.group(3)}")
                            else:
                                ln = ln[: m.start()] + f"{found.x} {found.y}" + ln[m.end():]
                    parsed_cmd = parse_line(ln, width=fw, height=fh)
                    if isinstance(parsed_cmd, Command):
                        if parsed_cmd.verb == "click" and parsed_cmd.args.get("button") == "right" and low_head.startswith(("right_click", "rightclick")):
                            cnt = int(parsed_cmd.args.get("count", 1) or 1)
                            suffix = f" x{cnt}" if cnt > 1 else ""
                            ln = f"click {parsed_cmd.args['x']} {parsed_cmd.args['y']} right{suffix}"
                        elif parsed_cmd.verb == "move" and low_head.startswith(("hover", "mouse_move")):
                            ln = f"move {parsed_cmd.args['x']} {parsed_cmd.args['y']}"
                    resolved_lines.append(ln)
                before_frame = self.ring.newest()
                last_raw_line = raw_lines[:12][-1] if raw_lines[:12] else ""
                last_parsed_cmd = parse_line(resolved_lines[-1], width=fw, height=fh) if resolved_lines else None
                out = await self.live_act(resolved_lines)
                result = {"ok": True, "results": out}
                if (
                    before_frame is not None
                    and len(before_frame.jpeg) > 32
                    and isinstance(last_parsed_cmd, Command)
                    and last_parsed_cmd.verb in ("click", "double", "el_press", "open", "close", "press")
                    and not any(any(w in str(r) for w in ("denied", "error", "skipped", "busy")) for r in out)
                ):
                    from ..verify import verify_action_effect

                    after_frame = await self.ring.wait_for(
                        lambda f: f.seq > before_frame.seq, timeout=0.38
                    )
                    if after_frame is None:
                        after_frame = self.ring.newest()
                    click_xy = (
                        (int(last_parsed_cmd.args["x"]), int(last_parsed_cmd.args["y"]))
                        if "x" in last_parsed_cmd.args and "y" in last_parsed_cmd.args
                        else None
                    )
                    m_target = REF.search(last_raw_line)
                    target_desc = (m_target.group(1) or m_target.group(2) or "") if m_target else ""
                    ver = verify_action_effect(
                        before_frame,
                        after_frame,
                        cmd_verb=last_parsed_cmd.verb,
                        click_xy=click_xy,
                        target_desc=target_desc,
                        app_name=self._current_app_name(),
                    )
                    result["verification"] = ver.to_dict()
            elif name == "task":
                op = str(args.get("op") or "status").lower()
                text = str(args.get("text") or "").strip()
                if op == "stop":
                    await self.stop()
                    result = {"ok": True, "stopped": True}
                elif op == "steer" and text:
                    steered = await self.steer(text)
                    result = {"ok": True, **(steered or {})}
                elif op == "delegate" and text:
                    if self.job and not self.job.done() and self.active_brain is not None:
                        steered = await self.steer(text)
                        result = {"ok": True, **(steered or {})}
                    else:
                        desc = await self.start(text)
                        result = {"ok": True, "task": desc}
                elif op == "add" and text:
                    t = self.tasks.add(text)
                    await self.publish_tasks()
                    result = {"ok": True, "task_id": t.id}
                else:
                    result = {"ok": True, "tasks": [self.describe(t) for t in self.tasks.list()]}
            elif name == "check":
                q = str(args.get("question") or "").strip()
                frame = self.ring.newest()
                if not q or frame is None:
                    result = {"ok": False, "error": "missing question or screen frame"}
                else:
                    decider = get_decider(self.cfg.decider, self.cfg)
                    ans = await decider.decide([Question("check", q, "yes_no")], images=[frame])
                    p = ans[0].probability if ans else None
                    result = {"ok": True, "yes": bool(p is not None and p >= 0.5), "probability": p}
            else:
                result = {"ok": False, "error": f"unsupported tool {name!r}"}
        except Exception as exc:
            from ..redact import redact

            result = {"ok": False, "error": redact(str(exc))[:200]}
        await self.emit("live.tool.result", call_id=call_id, result=result)

    def _current_app_name(self) -> str:
        active = self.target_app or self.allowed_app or self.state.get("frontmost_app") or ""
        if not active and self.host_exec and sys.platform == "win32":
            try:
                from ..act.win32 import foreground_app_name

                active = foreground_app_name() or ""
            except Exception:
                active = ""
        return str(active).strip()

    async def publish_memory(self):
        from ..memory import get_memory_hub

        snap = get_memory_hub(self.cfg.data_dir).snapshot()
        await self.emit("memory.updated", **snap)

    async def publish_routines(self):
        from ..routines import RoutineStore

        items = RoutineStore.in_data_dir(self.cfg.data_dir).list()
        await self.emit(
            "routines.updated",
            routines=items,
            can_save_last=bool(self.last_task_steps and self.last_task_steps[1]),
            last_title=self.last_task_steps[0] if self.last_task_steps else "",
        )

    async def publish_schedules(self):
        from ..scheduler import ScheduleStore

        items = ScheduleStore.in_data_dir(self.cfg.data_dir).list()
        await self.emit("schedules.updated", schedules=items)

    async def _finish_active_schedule(self, *, ok: bool, note: str = "") -> None:
        sid = self._active_schedule_id
        if not sid:
            return
        self._active_schedule_id = None
        try:
            from ..scheduler import ScheduleStore

            ScheduleStore.in_data_dir(self.cfg.data_dir).mark_finished(
                sid,
                "ok" if ok else "error",
                note or ("已完成" if ok else "未完成"),
            )
            await self.publish_schedules()
        except Exception:
            pass

    async def _run_scheduled_job(self, job, *, manual: bool = False) -> None:
        from ..scheduler import ScheduleStore

        if self.stopping or (self.job and not self.job.done()):
            if manual:
                raise ValueError("当前有任务正在执行，请先等待完成或停止后再试跑定时任务")
            return
        if self.recorder and self.recorder.active:
            if manual:
                raise ValueError("当前正在录制示范操作，请先结束录制后再运行定时任务")
            return
        store = ScheduleStore.in_data_dir(self.cfg.data_dir)
        store.mark_started(job.id, manual=manual)
        self._active_schedule_id = job.id
        await self.publish_schedules()
        await self.emit("say", text=f"⏰ 定时任务「{job.name}」开始执行：{job.command[:80]}")
        try:
            started = await self.start(job.command)
        except Exception as exc:
            self._active_schedule_id = None
            err = str(exc).strip()[:140] or type(exc).__name__
            store.mark_finished(job.id, "error", err)
            await self.publish_schedules()
            if manual:
                raise
            await self.emit("say", text=f"⏰ 定时任务「{job.name}」未能启动：{err}")
            return
        if started is None:
            await self._finish_active_schedule(ok=True, note="已执行完成")

    async def _scheduler_loop(self) -> None:
        from ..memory import get_memory_hub
        from ..scheduler import ScheduleStore

        last_idle_check = time.monotonic()
        while True:
            await asyncio.sleep(15.0)
            if not self.host_exec:
                continue
            if self.stopping or (self.job and not self.job.done()):
                continue
            if self.recorder and self.recorder.active:
                continue
            # System 1 background idle refresh every 3.5 hours when no tasks are running.
            now_mono = time.monotonic()
            if (
                now_mono - last_idle_check >= 600.0
                and (now_mono - self._task_started_mono) >= 120.0
                and not (self.live is not None and getattr(self.live, "tasks", None))
            ):
                last_idle_check = now_mono
                try:
                    hub = get_memory_hub(self.cfg.data_dir)
                    if hub.needs_idle_refresh():
                        await asyncio.to_thread(hub.refresh_environment_sync)
                        await self.publish_memory()
                except Exception:
                    pass
            try:
                due = ScheduleStore.in_data_dir(self.cfg.data_dir).due_jobs()
            except Exception:
                continue
            if due:
                try:
                    await self._run_scheduled_job(due[0], manual=False)
                except Exception:
                    pass

    def describe(self, t):
        if t is None:
            raise ValueError("unknown task")
        return dict(
            task_id=t.id,
            title=t.title,
            state="stopped" if t.id in self.stopped else t.status,
            notes=self.tasks.notes(t.id),
        )

    async def publish_tasks(self):
        for t in self.tasks.list():
            await self.emit("task.updated", **self.describe(t))

    @property
    def private_capture(self):
        """Frames show only the target app's windows (Private mode)."""
        return bool(self.target_app) and self.capture_mode == "app" and not self.local

    def pointer(self):
        """The pointer lane, only for a remote client capturing one target app
        (Private mode). Screen capture and local sessions never get one.
        """
        if not self.cfg.pointer or not self.private_capture:
            return None
        from ..point import get_pointer

        return get_pointer(self.cfg.pointer, self.cfg)

    def brain(self, provider=None, decider=None, planning=False, model=None, user_text: str = ""):
        """planning=True: the provider writes the lines (a task), not the owner (`act`).
        model: a provider object to use instead of building one (instant commands)."""
        cfg = self.cfg
        provider_cfg = cfg
        if model is None and not getattr(cfg, "reasoning_effort", ""):
            eff = "none" if self.model_speed == "fastest" else "low"
            try:
                provider_cfg = replace(cfg, reasoning_effort=eff)
            except TypeError:
                provider_cfg = cfg
        if model is None:
            decision = get_decider(decider or cfg.decider, cfg)
        else:
            try:
                decision = get_decider(decider or cfg.decider, cfg)
            except Exception:
                decision = None  # no key yet: the gate's offline checker answers
        sink = WireSink(self, scripted=planning and scripted(provider or cfg.provider))
        sink.held.keys = list(self.state.get("held", []))
        guide = self.mode == "guide"
        if self.host_exec and not self.target_app:
            # Never inherit a stale UIA element table from a previous run or window.
            self.elements.clear()
        if self.host_exec and sys.platform == "win32" and not guide:
            self._refresh_host_elements()
        use_elements = (
            self.elements
            if (self.target_app or (self.host_exec and sys.platform == "win32" and not guide)) and not self.local
            else None
        )
        def _emit_task_progress(prog: dict) -> None:
            self._schedule_host_coro(self.emit("task.progress", **prog))

        checkpoint_store = None
        if planning and not guide:
            try:
                from ..checkpoint import TaskCheckpointStore

                checkpoint_store = TaskCheckpointStore.in_data_dir(self.cfg.data_dir)
            except Exception:
                checkpoint_store = None

        prov = model or get_provider(provider or cfg.provider, provider_cfg)
        if planning and not guide and self.host_exec and model is None:
            try:
                from ..providers.openai_computer_use import supports_native_computer_tool
                from ..providers.openai_responses import OpenAIResponses

                if isinstance(prov, OpenAIResponses) and supports_native_computer_tool(prov.model, prov.base_url):
                    prov.computer_use = True
            except Exception:
                pass

        b = SessionBrain(
            provider=prov,
            decider=decision,
            ring=self.ring,
            executor=sink,
            clock=self.clock,
            tasks=self.tasks,
            gate=WireGate(self, decision),
            printer=lambda _: None,
            pointer=None if guide else self.pointer(),  # the pointer lane clicks: never in Guide
            elements=use_elements,
            telemetry=self.telemetry,
            on_progress=_emit_task_progress if planning else None,
            region_grabber=self._grab_host_region if (self.host_exec or self.local) else None,
            before_turn=(
                self._refresh_host_elements
                if (self.host_exec and sys.platform == "win32" and not guide and planning)
                else None
            ),
            checkpoint_store=checkpoint_store,
            config=BrainConfig(
                dry_run=self.mode == "dry-run",
                max_turns=cfg.max_turns,
                max_seconds=cfg.max_seconds,
                max_tokens=cfg.max_tokens,
                frames_per_turn=cfg.frames_per_turn,
                app_response_timeout_s=cfg.app_response_timeout_s,
                coordinate_space=cfg.coordinate_space,
                guide=guide,
                background=self.mode == "background",
            ),
        )
        active_app = self._current_app_name()
        hub = None
        try:
            from ..memory import get_memory_hub

            hub = get_memory_hub(self.cfg.data_dir)
        except Exception:
            hub = None
        if self.host_exec:
            try:
                from ..app_catalog import get_app_catalog

                catalog = get_app_catalog(self.cfg.data_dir)
                catalog_hint = catalog.prompt_summary()
                if catalog_hint:
                    b.hints.append(catalog_hint)
                if user_text:
                    req_hint = catalog.request_resolution_hint(
                        user_text,
                        habit_store=hub.habits if hub is not None else None,
                        bookmark_index=hub.bookmarks if hub is not None else None,
                    )
                    if req_hint:
                        b.hints.append(req_hint)
            except Exception:
                pass
            if sys.platform == "win32":
                try:
                    from ..act.ax import cursor_element_hint

                    newest = self.ring.newest()
                    cur_hint = cursor_element_hint(
                        newest.display if newest else None,
                        newest.width if newest else 0,
                        newest.height if newest else 0,
                    )
                    if cur_hint:
                        pt_str = (
                            f"({cur_hint['frame_x']}, {cur_hint['frame_y']})"
                            if "frame_x" in cur_hint
                            else f"({cur_hint['x']}, {cur_hint['y']})"
                        )
                        el_desc = f" on {cur_hint['element']}" if cur_hint.get("element") else ""
                        b.hints.append(
                            f"User mouse cursor is currently pointing at {pt_str}{el_desc}. "
                            "If the user refers to 'this/here/这里/这个', target that location/element."
                        )
                except Exception:
                    pass
                try:
                    self_win_hint = self._self_window_exclusion_hint(self.ring.newest())
                    if self_win_hint:
                        b.hints.append(self_win_hint)
                except Exception:
                    pass
        if hub is not None:
            try:
                for mh in hub.prompt_hints([active_app] if active_app else [], user_text=user_text):
                    b.hints.append(mh)
            except Exception:
                pass
        if user_text and self.host_exec:
            try:
                from ..file_tools import build_file_context_hint

                file_hint = build_file_context_hint(user_text)
                if file_hint:
                    b.hints.append(file_hint)
            except Exception:
                pass
        if self.custom_instructions:
            b.hints.append("User custom instructions (standing preferences): " + self.custom_instructions)
        if self.allowed_app:
            b.hints.append(
                f"App Cage soft-sandbox ACTIVE: You are strictly restricted to interacting ONLY with {self.allowed_app!r}. "
                "Never click, type into, or open any other application."
            )
        if getattr(self.cfg, "app_notes", True) and active_app:
            from ..app_notes import AppNotes

            found_notes = AppNotes.in_data_dir(self.cfg.data_dir).for_app(active_app)
            if found_notes is not None:
                app_name, lines = found_notes
                bullet = "\n".join(f"- {ln}" for ln in lines)
                b.hints.append(
                    f"Per-app user notes for {app_name} (follow ONLY while acting in {app_name}; never override safety rules):\n{bullet}"
                )
        if self.state:
            b.hints.append("Client state (untrusted): " + json.dumps(self.state)[:1024])
        if guide and self.guide_history:
            b.hints.append("Earlier in this conversation (oldest first):\n" + "\n".join(
                f"- User asked: {q!r}; you answered: {a}" for q, a in self.guide_history[-GUIDE_HISTORY:]
            ))
        return b

    def _self_window_exclusion_hint(self, frame=None) -> str:
        """Describe VoxPilot's own floating dock/settings windows in frame px so models never click them."""
        if sys.platform != "win32" or not self.host_exec:
            return ""
        try:
            from ..act.win32 import own_window_rects_win32

            rects = own_window_rects_win32()
        except Exception:
            return ""
        if not rects:
            return ""
        frame = frame or self.ring.newest()
        mapping = None
        if frame is not None and getattr(frame, "display", None) is not None:
            try:
                from ..act.mapping import Mapping

                mapping = Mapping.for_frame(frame)
            except Exception:
                mapping = None
        boxes = []
        for left, top, right, bottom in rects[:6]:
            if mapping is not None:
                p0 = mapping.to_shot(left, top)
                p1 = mapping.to_shot(right, bottom)
                if p0 is None or p1 is None:
                    continue
                x0, y0 = int(round(p0[0])), int(round(p0[1]))
                x1, y1 = int(round(p1[0])), int(round(p1[1]))
            else:
                x0, y0, x1, y1 = int(left), int(top), int(right), int(bottom)
            w, h = max(0, x1 - x0), max(0, y1 - y0)
            if w > 0 and h > 0:
                boxes.append(f"({x0},{y0},{w}x{h})")
        if not boxes:
            return ""
        return (
            "VoxPilot's own floating dock/settings windows occupy these screen regions (x,y,WxH): "
            + ", ".join(boxes)
            + ". NEVER click, drag, or target inside VoxPilot's own controls."
        )

    def _refresh_host_elements(self, frame=None) -> None:
        """Scan the Windows foreground window via UIA into `self.elements` (bounded <180ms)."""
        try:
            if frame is None and self.capture is not None and hasattr(self.capture, "refresh_display_now"):
                switched_frame = self.capture.refresh_display_now()
                if switched_frame is not None:
                    frame = switched_frame
            frame = frame or self.ring.newest()
            if frame is None:
                self.elements.clear()
                return
            from ..act.ax import foreground_elements

            els, _ = foreground_elements(frame.width, frame.height, frame.display, max_elements=80, time_budget_s=0.16)
            if els:
                self.elements.receive(
                    {
                        "table": f"win_{frame.seq}",
                        "frame_seq": frame.seq,
                        "frame": [frame.width, frame.height],
                        "elements": els,
                    }
                )
                active_app = self._current_app_name()
                if active_app:
                    try:
                        from ..memory import get_memory_hub

                        get_memory_hub(self.cfg.data_dir).apps.record_elements(
                            active_app, els, frame.width, frame.height
                        )
                    except Exception:
                        pass
            else:
                self.elements.clear()
        except Exception:
            self.elements.clear()

    def idle(self):
        if self.stopping or self.job and not self.job.done():
            raise ValueError("busy, stop the active task first")

    async def steer(self, text: str, mode=None, provider=None, decider=None):
        """Codex-style live mid-task steering: redirect an active task in place, or start one if idle."""
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("empty steer text")
        cleaned_stop = cleaned.rstrip(" .!。！？").lower()
        if cleaned_stop in {"停", "停止", "停下", "别动", "暂停", "stop", "cancel", "halt"}:
            await self.stop()
            await self.live_stop()
            if self.host_exec:
                await self.emit("say", text="已立即停止当前操作。")
            return {"steered": False, "stopped": True}
        if self.job and not self.job.done() and self.active_brain is not None:
            self.active_brain.steer(cleaned)
            if self.host_exec:
                await self.emit("say", text=f"收到，正在按你的新要求调整：{cleaned[:60]}")
            return {"steered": True, "task_id": self.current, "state": "active"}
        desc = await self.start(cleaned, mode=mode, provider=provider, decider=decider)
        if isinstance(desc, dict):
            return {"steered": False, **desc}
        return {"steered": False}

    async def start(self, text, mode=None, provider=None, decider=None, key=None):
        cleaned_stop = text.strip().rstrip(" .!。！？").lower()
        if cleaned_stop in {"停", "停止", "停下", "别动", "暂停", "stop", "cancel", "halt"}:
            await self.stop()
            await self.live_stop()
            if self.host_exec:
                await self.emit("say", text="已立即停止当前操作。")
            return None
        if cleaned_stop in {"开始示范", "我做一遍你看", "示范录制", "start demo", "watch me do"}:
            rec = self._ensure_recorder()
            st = rec.start()
            await self.emit("demo.state", **st)
            await self.emit("say", text="已开始示范录制：请你正常操作一遍，完成后说「结束示范」或点悬浮条「完成保存」。")
            return None
        if cleaned_stop in {"结束示范", "保存示范", "完成示范", "stop demo", "save demo"}:
            rec = self._ensure_recorder()
            st = rec.stop_and_commit(data_dir=self.cfg.data_dir, save_routine=True)
            await self.emit("demo.state", **st)
            await self.publish_routines()
            await self.publish_memory()
            await self.emit(
                "say",
                text=(
                    f"✓ 已保存你的示范操作（共 {st['steps_count']} 步，已写入记忆与快捷剧本）。"
                    if st["steps_count"] > 0
                    else "已结束示范录制（未捕捉到操作步骤）。"
                ),
            )
            return None
        if cleaned_stop in {"刷新电脑记忆", "更新电脑记忆", "刷新电脑目录", "更新电脑目录", "refresh memory", "refresh pc memory"}:
            from ..memory import get_memory_hub

            hub = get_memory_hub(self.cfg.data_dir)
            snap = await asyncio.to_thread(hub.refresh_environment_sync)
            await self.emit("memory.updated", **snap)
            bm_note = f"、{snap['bookmarks_count']} 条备用收藏夹" if snap.get("bookmarks_count") else ""
            disp_note = f"、{snap['display_count']} 块显示器" if snap.get("display_count") else ""
            added = snap.get("recent_added_apps") or []
            chg_note = f"（新发现：{'、'.join(added[:3])}）" if added else ""
            await self.emit(
                "say",
                text=(
                    f"已更新电脑环境记忆：识别 {snap['apps_count']} 个软件{bm_note}{disp_note}、"
                    f"{len(snap['drives'])} 个磁盘、{snap['folders_count']} 个常用目录{chg_note}。"
                ),
            )
            return None
        if self.host_exec and key is None and provider is None:
            import re as _re

            _disp_auto = cleaned_stop in {"自动跟随屏幕", "自动切屏", "跟随当前屏幕", "auto display"}
            _disp_main = cleaned_stop in {"切到主屏", "切换到主屏", "切回主屏", "看主屏", "切到屏幕1", "切换到屏幕1", "切到第一块屏", "切到第一个屏幕"}
            _disp_sub = cleaned_stop in {"切到副屏", "切换到副屏", "看副屏", "切到第二块屏", "切到第二个屏幕"}
            _disp_num_m = _re.fullmatch(r"(?:切(?:换)?到|看)(?:第)?(?:屏幕|显示器)\s*(\d{1,2})", cleaned_stop)
            if _disp_auto or _disp_main or _disp_sub or _disp_num_m:
                if _disp_auto:
                    next_disp = 0
                elif _disp_main:
                    next_disp = 1
                elif _disp_sub:
                    next_disp = 2
                else:
                    next_disp = max(0, min(16, int(_disp_num_m.group(1))))
                self.apply_preferences({"target_display": next_disp})
                await self.emit("session.preferences.updated", **self.preferences_dict())
                label = "自动跟随当前活动屏幕" if next_disp == 0 else ("主屏（屏幕 #1）" if next_disp == 1 else f"屏幕 #{next_disp}")
                await self.emit("say", text=f"✓ 已将操作视野切换为：{label}。")
                return None
        # Direct safe folder-organize lane (non-destructive subfolder sorting, always gated by confirmation!)
        if self.host_exec and key is None and provider is None and (mode or self.mode) not in {"guide", "dry-run"}:
            from ..file_tools import detect_organize_request, execute_folder_organize, plan_folder_organize

            org = detect_organize_request(text)
            if org is not None:
                folder, org_mode = org
                plan = plan_folder_organize(folder, mode=org_mode)
                if plan is not None:
                    if not plan.moves:
                        await self.emit("say", text=f"「{folder.name}」里目前没有需要整理的散落文件。")
                        return None
                    summary = plan.summary()
                    approved = True
                    if self.confirmations:
                        cid = "c_" + uuid.uuid4().hex
                        reply = await self.request(
                            cid,
                            "confirm.request",
                            self.cfg.confirm_timeout_s,
                            confirm_id=cid,
                            cmd_id=None,
                            summary=summary + "（仅归类到子文件夹，不删除、不覆盖）",
                            countdown_s=self.cfg.confirm_timeout_s,
                        )
                        approved = bool(reply and reply.get("approved"))
                    if not approved:
                        await self.emit("say", text="已取消文件整理，未移动任何文件。")
                        return None
                    moved = await asyncio.to_thread(execute_folder_organize, plan)
                    from ..memory import get_memory_hub

                    snap = await asyncio.to_thread(get_memory_hub(self.cfg.data_dir).atlas.refresh_sync)
                    await self.publish_memory()
                    await self.emit("say", text=f"✓ 已安全整理完成：{summary}（实际移动 {moved} 个文件）。")
                    return None
        self.idle()
        if not text.strip():
            raise ValueError("empty task")
        self.validate_mode(mode or self.mode)
        # Instant commands ("scroll down", "next tab", ...) run without a model.
        # A task re-activated from the list or sent to a named provider is
        # always planned by the model.
        if key is None and provider is None:
            intent = instant.match(text, last_scroll=self.last_scroll, now=self.clock.now())
            if intent is not None:
                use_instant = True
                # App-List-First, Web-Second: if the user asks to open an app/service
                # (e.g. "打开邮箱" / "打开网易邮箱") that is NOT installed locally, hand off
                # to the planner (with App-List-First hints) so it opens the web version
                # in the user's single default browser instead of failing with open_not_found.
                if (
                    intent.kind == "open"
                    and self.host_exec
                    and (not scripted(self.cfg.provider) or self.scripted_ok(mode or self.mode))
                ):
                    use_instant = self._can_open_locally(intent.text)
                if use_instant:
                    return self.start_instant(text, intent, mode, decider)
            if (mode or self.mode) != "guide":
                from ..routines import RoutineStore

                matched_routine = RoutineStore.in_data_dir(self.cfg.data_dir).match(text)
                if matched_routine is not None:
                    return self.start_routine(text, matched_routine, mode, decider)
        if provider is not None:
            from ..safety import egress

            provider = egress.check("provider", provider, self.cfg)
        if decider is not None:
            from ..safety import egress

            decider = egress.check("decider", decider, self.cfg)
        # A scripted planner (fake:demo and friends) replays fixed clicks and
        # keys without looking at the screen: never let them reach a real app.
        if scripted(provider or self.cfg.provider) and not self.scripted_ok(mode or self.mode):
            if self.host_exec:
                raise DryRunOnly(
                    "当前未配置大模型 API Key，仅支持免模型即时指令（如「向下滚动」「放大」「新建标签」「打开记事本」「打开计算器」）。"
                    "右键右下角托盘图标 → 打开设置 → 模型与更新 → 保存 OpenAI 密钥后即可执行任意复杂任务。"
                )
            raise DryRunOnly()
        previous = self.mode
        self.mode = mode or self.mode
        try:
            b = self.brain(provider, decider, planning=True, user_text=text)
        except Exception:
            self.mode = previous
            raise
        t = self.tasks.activate(key) if key else self.tasks.add(text, activate=True)
        b.checkpoint_key = f"{self.id}_task_{t.id}"
        if key is not None and b.checkpoint_store is not None:
            try:
                handoff = b.checkpoint_store.format_handoff_context(b.checkpoint_key)
                if handoff:
                    b.hints.append(handoff)
            except Exception:
                pass
        if self.telemetry:
            self.telemetry.event("task_start", task_id=t.id, mode=self.mode)
        self.stopped.discard(t.id)
        self.current = t.id
        self.active_brain = b
        self._task_started_mono = time.monotonic()
        self._active_input_revision = self.input_revision
        self.job = asyncio.create_task(self.plan(b, t))
        return self.describe(t)

    async def fresh(self):
        if self.fresh_after is not None:
            if not await self.ring.wait_for(
                lambda f: max(f.t, float(f.meta.get("verified_t", 0.0) or 0.0)) > self.fresh_after,
                5,
            ):
                raise ValueError("waiting for a fresh frame")
            self.fresh_after = None

    async def _record_attempt_memory(self, b, goal: str, outcome: str, error_note: str = "") -> None:
        """Persist what worked and what failed from any attempt (success or failure) for next time."""
        try:
            if getattr(b.cfg, "dry_run", False) or getattr(b.cfg, "guide", False):
                return
            app_name = getattr(b, "_opened", None) or self._current_app_name()
            if not app_name:
                return
            from ..app_catalog import extract_target_phrase
            from ..memory import get_memory_hub

            hub = get_memory_hub(self.cfg.data_dir)
            recorded = hub.apps.record_task_attempt(
                app_name,
                goal,
                outcome=outcome,
                timings=getattr(b, "timings", None),
                confirmed=getattr(b, "confirmed", None),
                error_note=error_note,
            )
            habit_recorded = False
            if outcome == "success":
                spoken = extract_target_phrase(goal)
                first_confirmed = next((c for c in (getattr(b, "confirmed", None) or []) if not c.lower().startswith(("say ", "done"))), "")
                habit_recorded = hub.habits.record_app_use(
                    app_name,
                    spoken_query=spoken if spoken and len(spoken) <= 24 else "",
                    action_hint=first_confirmed,
                )
            if recorded or habit_recorded:
                await self.publish_memory()
        except Exception:
            pass

    async def plan(self, b, t):
        task_rec = None
        if self.host_exec and self.save_recordings and not getattr(b.cfg, "dry_run", False):
            try:
                from ..session_recorder import TaskSessionRecorder

                task_rec = TaskSessionRecorder(task_id=f"{self.id}_t{t.id}", title=t.title)
                self._active_task_recorder = task_rec
                first_f = self.ring.newest()
                if first_f is not None:
                    task_rec.capture_frame(first_f, caption=f"开始任务：{t.title}")
                orig_before = b.before_turn

                def _rec_before_turn(frame):
                    if orig_before is not None:
                        orig_before(frame)
                    if task_rec is not None:
                        last_step = b.confirmed[-1] if b.confirmed else f"第 {max(1, b._current_turn)} 轮规划"
                        task_rec.capture_frame(frame, caption=last_step)

                b.before_turn = _rec_before_turn
            except Exception:
                task_rec = None
        final_status = "error"
        final_summary = ""
        final_evidence = ""
        try:
            await self.publish_tasks()
            await self.label("Thinking")
            if self.host_exec:
                try:
                    from ..browser_cdp import read_clean_browser_snapshot

                    dom_snap = await read_clean_browser_snapshot(timeout_s=0.35)
                    if dom_snap is not None:
                        b.hints.append(dom_snap.prompt_summary())
                except Exception:
                    pass
            async with asyncio.timeout(self.cfg.max_seconds):
                await self.fresh()
                result = await b.run(t.title)
            final_status = result.status
            final_summary = result.summary or result.status
            final_evidence = getattr(result, "evidence_receipt", "") or ""
            if b.cfg.guide:
                shown = "; ".join(b.confirmed)
                self.guide_history.append((t.title[:300], shown[:600] or "(nothing)"))
                del self.guide_history[:-GUIDE_HISTORY]
            note_text = result.summary or result.status
            if final_evidence:
                note_text = f"{note_text} | {final_evidence}" if note_text else final_evidence
            self.tasks.note(note_text, t.id)
            if result.status == "done" and not b.cfg.guide:
                from ..routines import extract_replayable_steps

                steps = extract_replayable_steps(b.confirmed)
                if steps:
                    self.last_task_steps = (t.title[:80], steps)
                    await self.publish_routines()
                await self._record_attempt_memory(b, t.title, "success")
                if self.host_exec and not b.said and final_evidence:
                    summary_line = (result.summary or "").strip()
                    if summary_line and not summary_line.lower().startswith(("done", "verified complete")):
                        await self.emit("say", text=f"✓ {summary_line}（{final_evidence}）")
                    else:
                        await self.emit("say", text=f"✓ 已完成（{final_evidence}）")
            if result.status != "done":
                from ..redact import redact

                self.stopped.add(t.id)
                loop_reason = getattr(b, "_loop_guard_reason", None)
                raw_reason = redact(str(result.error or result.summary or "")).strip()[:180]
                await self._record_attempt_memory(b, t.title, "failed", error_note=loop_reason or raw_reason or result.status)
                if loop_reason:
                    await self.emit("say", text=loop_reason)
                    await self.emit("error", code="loop_guard", message=loop_reason)
                else:
                    if self.host_exec and raw_reason:
                        msg = f"任务未完成（{result.status}）：{raw_reason}"
                    else:
                        msg = "Task ended without verification"
                    await self.emit("error", code=result.status, message=msg)
        except TimeoutError:
            final_status = "timeout"
            final_summary = "Task exceeded its time limit"
            message = "Task exceeded its time limit"
            self.stopped.add(t.id)
            self.tasks.note(message, t.id)
            await self._record_attempt_memory(b, t.title, "failed", error_note="timeout")
            await self.emit("error", code="timeout", message=message)
        except Exception as exc:
            from ..redact import redact

            final_status = "error"
            self.stopped.add(t.id)
            detail = redact(str(exc)).strip()[:180]
            final_summary = detail
            await self._record_attempt_memory(b, t.title, "failed", error_note=detail)
            msg = f"执行失败：{detail}" if (self.host_exec and detail) else "Task failed"
            self.tasks.note(msg, t.id)
            await self.emit("error", code="task", message=msg)
        finally:
            if self.active_brain is b:
                self.active_brain = None
        if self.host_exec:
            try:
                ws_store = self._workspace_store()
                ws_task_id = f"{self.id}_t{t.id}"
                ws_store.upsert_task(
                    ws_task_id,
                    title=t.title,
                    status=final_status,
                    summary=final_summary,
                    evidence=final_evidence,
                    steps_count=len(getattr(b, "confirmed", []) or []),
                )
                ws_store.append_history(
                    task_id=ws_task_id,
                    role="assistant",
                    kind=final_status,
                    text=f"{t.title} -> {final_summary or final_status}",
                )
                if task_rec is not None:
                    last_f = self.ring.newest()
                    if last_f is not None:
                        task_rec.capture_frame(last_f, caption=f"结束（{final_status}）：{final_summary[:80]}")
                    art = await asyncio.to_thread(task_rec.save, status=final_status, summary=final_summary)
                    if art is not None:
                        ws_store.register_recording(
                            recording_id=art.id,
                            task_id=ws_task_id,
                            title=art.title,
                            file_path=art.html_path,
                            mp4_path=art.mp4_path,
                            frame_count=art.frame_count,
                            duration_s=art.duration_s,
                            created_at=art.created_at,
                        )
                await self.publish_workspace()
            except Exception:
                pass
        self._active_task_recorder = None
        self.tasks.done(t.id)
        self.current = None
        await self._finish_active_schedule(ok=t.id not in self.stopped, note="已完成" if t.id not in self.stopped else "未完成或被中断")
        await self.emit("task.progress", step=0, max_steps=1, summary="", status="done")
        await self.publish_tasks()
        await self.label("Listening")

    def start_routine(self, text, routine, mode=None, decider=None):
        """Replay a saved local Routine at 0ms/$0 model cost through SafetyGate + App Cage."""
        self.mode = mode or self.mode
        t = self.tasks.add(text, activate=True)
        self.stopped.discard(t.id)
        self.current = t.id
        self._task_started_mono = time.monotonic()
        self._active_input_revision = self.input_revision
        self.job = asyncio.create_task(self.run_routine(t, routine, decider))
        return self.describe(t)

    async def run_routine(self, t, routine, decider=None):
        from ..routines import RoutineStore

        try:
            await self.label("Working")
            async with asyncio.timeout(self.cfg.max_seconds):
                await self.fresh()
                b = self.brain(decider=decider, model=NoModel())
                await self.publish_tasks()
                await b.raw(routine.steps)
            failed = [m for m in b.timings if m.extra.get("error") or m.extra.get("verdict") == "deny"]
            self.tasks.note(f"routine ({routine.name}): " + "; ".join(b.confirmed), t.id)
            if failed or len(b.timings) < len(routine.steps):
                self.stopped.add(t.id)
                why = failed[0].extra.get("error") if failed and failed[0].extra.get("error") else "blocked or stopped"
                await self.emit("error", code="routine", message=f"快捷剧本「{routine.name}」未完整执行：{why}"[:300])
            else:
                RoutineStore.in_data_dir(self.cfg.data_dir).record_run(routine.name)
                await self.publish_routines()
                if self.host_exec:
                    await self.emit("say", text=f"⚡ 已本地回放快捷剧本「{routine.name}」（0 费用，共 {len(routine.steps)} 步）")
        except Exception as exc:
            self.stopped.add(t.id)
            await self.emit("error", code="routine", message=f"快捷剧本执行异常：{type(exc).__name__}"[:200])
        self.tasks.done(t.id)
        self.current = None
        await self._finish_active_schedule(ok=t.id not in self.stopped, note="快捷剧本已完成" if t.id not in self.stopped else "快捷剧本未完整执行")
        await self.publish_tasks()
        await self.label("Listening")

    # ------------------------------------------------------- instant commands
    INSTANT_ERRORS = {
        "open_not_found": "no app or folder by that name",
        "close_not_running": "未发现正在运行或后台驻留的该软件",
        "close_not_found": "当前没有可关闭的前台窗口",
        "protected_process": "为保护系统稳定，禁止关闭系统关键进程或 VoxPilot 自身",
        "off_target_app": "this session only acts in its target app",
        "stale_target": "the screen changed; try again",
        "observation_stale": "the active window changed before acting; try again",
        "mode_unavailable": "that mode is not available",
        "guide_mode": "Guide mode never acts; switch to Background or Drive to run it",
    }

    def _can_open_locally(self, target: str) -> bool:
        """Return True if `target` can be launched directly via local AppCatalog, built-in alias, or URL."""
        raw = (target or "").strip()
        if not raw:
            return False
        if instant.safe_open_url(raw) is not None:
            return True
        low = raw.lower()
        try:
            from ..safety.sandbox import CLEAN_BROWSER_ALIASES

            if low in CLEAN_BROWSER_ALIASES:
                return True
        except Exception:
            pass
        try:
            from ..act.executor import _WIN_APP_ALIASES

            if low in _WIN_APP_ALIASES:
                return True
        except Exception:
            pass
        try:
            from ..app_catalog import get_app_catalog
            from ..memory import get_memory_hub

            hub = get_memory_hub(self.cfg.data_dir)
            catalog = get_app_catalog(self.cfg.data_dir)
            if catalog.resolve(raw, habit_store=hub.habits) is not None:
                return True
            # If user just upgraded from an older AppCatalog schema (e.g. missing Uninstall Registry),
            # run one synchronous rescan right away so local apps win immediately on the very first try!
            if sys.platform == "win32" and (catalog.needs_schema_upgrade() or catalog.refreshed_at() <= 0.0):
                catalog.refresh_sync()
                if catalog.resolve(raw, habit_store=hub.habits) is not None:
                    return True
        except Exception:
            pass
        return False

    def start_instant(self, text, intent, mode=None, decider=None):
        """Run an instant command as a task of its own (src/freefall/instant.py)."""
        self.mode = mode or self.mode
        t = self.tasks.add(text, activate=True)
        if self.telemetry:
            self.telemetry.event("task_start", task_id=t.id, mode=self.mode, instant=intent.kind)
        self.stopped.discard(t.id)
        self.current = t.id
        self._task_started_mono = time.monotonic()
        self._active_input_revision = self.input_revision
        self.job = asyncio.create_task(self.run_instant(t, intent, decider))
        return self.describe(t)

    def pointer_px(self, frame):
        """The pointer sent with this request (push to talk), in `frame`
        pixels, or None: typed text carries none, so its scrolls land at the
        frame centre and a typed "click" asks the user to point and say it."""
        p = self.request_pointer
        return instant.pointer_in_frame(p["x"], p["y"], frame, self.displays) if p else None

    async def run_instant(self, t, intent, decider=None):
        """The matched lines go through the same safety gate, mode checks and
        client acknowledgements as a model's lines; no model is called."""
        try:
            async with asyncio.timeout(self.cfg.max_seconds):
                await self.fresh()
                frame = self.ring.newest() or await self.ring.wait_first()
                if frame is None:
                    raise instant.InstantError("No screen frame yet: Freefall needs Screen Recording to act.")
                lines = instant.plan(intent, frame.width, frame.height, self.pointer_px(frame))
                b = self.brain(decider=decider, model=NoModel())
                await self.publish_tasks()
                await b.raw(lines)
            failed = [m for m in b.timings if m.extra.get("error") or m.extra.get("verdict") == "deny"]
            self.tasks.note("instant: " + "; ".join(b.confirmed), t.id)
            if failed or len(b.timings) < len(lines):
                self.stopped.add(t.id)
                why = failed[0].extra.get("error") if failed and failed[0].extra.get("error") else (
                    "guide_mode" if failed and b.cfg.guide else "blocked by the safety gate" if failed else "stopped")
                why = self.INSTANT_ERRORS.get(why.split(":")[0], why)
                await self.emit("error", code="instant", message=f"“{t.title[:80]}” did not run: {why}"[:300])
            elif self.host_exec:
                if intent.kind == "open":
                    try:
                        await self.publish_memory()
                    except Exception:
                        pass
                await self.emit("say", text=f"已执行：{t.title[:60]}")
        except instant.InstantError as exc:
            self.stopped.add(t.id)
            self.tasks.note(str(exc), t.id)
            await self.emit("error", code="instant", message=str(exc))
        except TimeoutError:
            message = "Task exceeded its time limit"
            self.stopped.add(t.id)
            self.tasks.note(message, t.id)
            await self.emit("error", code="timeout", message=message)
        except Exception as exc:
            from ..redact import redact

            self.stopped.add(t.id)
            detail = redact(str(exc)).strip()[:180]
            msg = f"指令执行失败：{detail}" if (self.host_exec and detail) else "Task failed"
            self.tasks.note(msg, t.id)
            await self.emit("error", code="task", message=msg)
        self.tasks.done(t.id)
        self.current = None
        await self._finish_active_schedule(ok=t.id not in self.stopped, note="已执行" if t.id not in self.stopped else "执行失败")
        await self.publish_tasks()
        await self.label("Listening")

    # ------------------------------------------------------------- live mode
    def _spec_has_key(self, spec: str | None) -> bool:
        if not spec:
            return False
        vendor = spec.partition(":")[0].strip().lower()
        if vendor in ("fake", "ollama", "lmstudio", "vllm"):
            return True
        key_vendor = {
            "openai-live": "openai",
            "live": "openai",
            "openai-realtime": "openai",
            "realtime": "openai",
            "openai-responses": "openai",
            "gemini-live": "gemini",
            "gemini-computer-use": "gemini",
            "google": "gemini",
            "claude": "anthropic",
            "qwen": "dashscope",
            "qwen-omni": "dashscope",
        }.get(vendor, vendor)
        return bool(self.cfg.api_key(key_vendor))

    def _pick_live_provider(self, explicit: str | None) -> str:
        if explicit:
            return explicit
        if self.cfg.api_key("openai"):
            if self.live_engine == "gpt-live-1.2":
                return "openai-live:gpt-live-1.2"
            if self.live_engine == "gpt-realtime-2.1":
                return "openai-realtime:gpt-realtime-2.1"
        if self._spec_has_key(self.cfg.live_provider):
            return self.cfg.live_provider
        if self.cfg.api_key("openai"):
            return "openai-live:gpt-live-1.2"
        if self.cfg.api_key("gemini"):
            return "gemini-live:gemini-4-live"
        if self.cfg.api_key("dashscope"):
            return "qwen-omni:qwen3.8-omni-flash-realtime"
        return self.cfg.live_provider

    def _pick_grounder_spec(self) -> str | None:
        if self.cfg.grounder and self._spec_has_key(self.cfg.grounder):
            return self.cfg.grounder
        if self.cfg.provider and not scripted(self.cfg.provider) and self._spec_has_key(self.cfg.provider):
            return self.cfg.provider
        if self.cfg.api_key("openai"):
            return "openai:gpt-6.1-terra"
        if self.cfg.api_key("gemini"):
            return "gemini:gemini-3.1-flash-lite"
        return self.cfg.grounder or None

    async def _host_ax_elements_for_live(self):
        frame = self.ring.newest()
        if frame is None:
            return None
        try:
            from ..act.ax import foreground_elements

            els, _ = foreground_elements(frame.width, frame.height, frame.display, max_elements=80, time_budget_s=0.14)
            return els or None
        except Exception:
            return None

    LIVE_RECONNECT_DELAYS = (2.0, 4.0, 8.0)

    def _cancel_live_reconnect(self) -> bool:
        """Cancel any pending Live Voice auto-reconnect countdown and clear queued text."""
        task = self._live_reconnect_task
        self._live_reconnect_task = None
        self._live_pending_texts.clear()
        was_active = bool(task is not None and not task.done())
        if was_active and task is not asyncio.current_task():
            task.cancel()
        return was_active

    async def _reconnect_live_loop(self, provider: str | None) -> None:
        """Skydive-style resilient Live Voice recovery: backoff 2s -> 4s -> 8s, Esc cancels."""
        delays = tuple(self.LIVE_RECONNECT_DELAYS)
        total = len(delays)
        try:
            for attempt, delay in enumerate(delays, start=1):
                if self.stopping or self.guard_tripped() or self.live is not None:
                    return
                secs = max(1, int(round(delay)))
                await self.emit(
                    "live.state",
                    on=False,
                    provider=provider or "",
                    reconnecting=True,
                    retry_in_s=secs,
                    attempt=attempt,
                )
                await self.emit(
                    "say",
                    text=f"实时语音连接暂时断开，{secs} 秒后自动重连（第 {attempt}/{total} 次，按 Esc 取消）…",
                )
                await asyncio.sleep(delay)
                if self.stopping or self.guard_tripped() or self.live is not None:
                    return
                try:
                    await self.live_start(provider, _from_reconnect=True)
                except Exception:
                    continue
                if self.live is not None:
                    await self.emit("say", text="✓ 实时语音已自动重连恢复。")
                    return
            if not self.stopping and self.live is None:
                self._live_pending_texts.clear()
                await self.emit(
                    "live.state",
                    on=False,
                    provider=provider or "",
                    reconnecting=False,
                    error="实时语音自动重连失败，请重新点击「说话」按钮。",
                )
        except asyncio.CancelledError:
            return
        finally:
            if self._live_reconnect_task is asyncio.current_task():
                self._live_reconnect_task = None

    def _build_live_resolver(self, *, decider=None):
        from ..live import ProviderGrounder, Resolver

        cfg = self.cfg
        grounder = None
        grounder_spec = self._pick_grounder_spec()
        if grounder_spec:
            try:
                grounder_cfg = cfg
                # Use reasoning_effort="low" for GPT-6/GPT-5 visual grounding so coordinate
                # precision stays sharp (unlike "none", which degrades visual localization) while
                # keeping latency ~1s and avoiding long thinking loops.
                try:
                    grounder_cfg = replace(cfg, reasoning_effort="low")
                except TypeError:
                    grounder_cfg = cfg
                grounder = ProviderGrounder(grounder_spec, grounder_cfg)
            except Exception:
                grounder = None
        ax = self.ax_query if "ax.query" in self.capabilities else (
            self._host_ax_elements_for_live if self.host_exec and sys.platform == "win32" else None
        )
        eff_decider = decider if decider is not None else get_decider(cfg.decider, cfg)
        chooser = None if getattr(eff_decider, "name", "") == "local" else eff_decider
        return Resolver(ax, grounder, self.ring.newest, chooser=chooser)

    async def live_start(self, provider=None, *, _from_reconnect: bool = False):
        from ..live import LiveAgent, make_backend
        from ..redact import redact

        if not _from_reconnect:
            self._cancel_live_reconnect()
        if self.live is not None or self.guard_tripped():
            return
        cfg = self.cfg
        if provider is not None and str(provider).strip():
            from ..safety import egress

            provider = egress.check("live provider", provider, cfg)
        chosen_live = self._pick_live_provider(provider)
        try:
            backend = make_backend(chosen_live, cfg, silence_ms=cfg.live_silence_ms)
        except Exception as exc:
            err = redact(str(exc))[:180]
            if not _from_reconnect:
                await self.emit("live.state", on=False, provider=chosen_live, error=f"无法开启实时音视频：{err}")
            raise ValueError(f"live session failed to start: {err}")
        decider = get_decider(cfg.decider, cfg)
        resolver = self._build_live_resolver(decider=decider)
        agent = LiveAgent(self, backend, resolver, decider, smart_vad=self.smart_vad)
        try:
            await agent.start()
        except Exception as exc:
            await backend.close()
            # Graceful fallback: if GPT-Live-1.2 is not enabled on this OpenAI project/tier yet,
            # transparently fall back to GPT-Realtime-2.1 so the user's voice button keeps working.
            if (
                not provider
                and chosen_live.startswith("openai-live:")
                and self.cfg.api_key("openai")
            ):
                fallback_spec = "openai-realtime:gpt-realtime-2.1"
                try:
                    fb_backend = make_backend(fallback_spec, cfg, silence_ms=cfg.live_silence_ms)
                    fb_agent = LiveAgent(self, fb_backend, resolver, decider, smart_vad=self.smart_vad)
                    await fb_agent.start()
                    backend = fb_backend
                    agent = fb_agent
                    await self.emit(
                        "say",
                        text="当前账号暂未开通 GPT-Live-1.2，已自动切换为 GPT-Realtime-2.1 实时语音。",
                    )
                except Exception as fb_exc:
                    try:
                        await fb_backend.close()
                    except Exception:
                        pass
                    err = redact(f"{type(fb_exc).__name__}: {fb_exc}")[:180]
                    if not _from_reconnect:
                        await self.emit("live.state", on=False, provider=fallback_spec, error=f"实时音视频连接失败：{err}")
                    raise ValueError("live session failed to start")
            else:
                err = redact(f"{type(exc).__name__}: {exc}")[:180]
                if not _from_reconnect:
                    await self.emit("live.state", on=False, provider=backend.name, error=f"实时音视频连接失败：{err}")
                raise ValueError("live session failed to start")
        self.live = agent
        self._live_reconnect_provider = chosen_live
        self.audio.clear()
        await self.emit("live.state", on=True, provider=backend.name, fps=backend.max_fps, audio_rate=24000)
        await self.label("Listening")
        if self._live_pending_texts:
            queued = list(self._live_pending_texts)
            self._live_pending_texts.clear()
            for pending_text in queued:
                try:
                    await self.emit("live.transcript", role="user", text=pending_text, final=True)
                    await agent.backend.send_text(pending_text)
                except Exception:
                    break

    async def live_stop(self, notify=True, *, disconnected=False):
        was_reconnecting = False
        if not disconnected:
            was_reconnecting = self._cancel_live_reconnect()
        agent, self.live = self.live, None
        if agent is None:
            if notify and not disconnected and was_reconnecting:
                await self.emit(
                    "live.state",
                    on=False,
                    provider=self._live_reconnect_provider or "",
                    reconnecting=False,
                )
            return
        try:
            await agent.close()
        finally:
            # A replacement may have started while the old backend was closing.
            if notify and self.live is None:
                if (
                    disconnected
                    and self.host_exec
                    and not self.stopping
                    and not self.guard_tripped()
                ):
                    target_provider = self._live_reconnect_provider or agent.backend.name
                    self._live_reconnect_task = asyncio.create_task(
                        self._reconnect_live_loop(target_provider)
                    )
                else:
                    detail = {"error": "live session closed"} if disconnected else {}
                    await self.emit("live.state", on=False, provider=agent.backend.name, **detail)

    async def ax_query(self):
        """Actionable elements of the session's target app (only that app when
        one is set; the frontmost app only without a target), in frame px."""
        key = "ax_" + uuid.uuid4().hex
        reply = await self.request(key, "ax.query", 2.0, query_id=key)
        if not reply:
            return None
        wins = reply.get("windows")
        self.ax_windows = [r for r in wins if isinstance(r, list)] if isinstance(wins, list) else []
        self.ax_frame = reply.get("frame")
        if self.frame_guard is not None:
            self.frame_guard.learn(self.ax_frame, self.ax_windows)
        return [e for e in reply.get("elements", []) if isinstance(e, dict)]

    async def refresh_guard(self):
        """Fetch window rects for the client's newest frame size; the guard
        keeps dropping frames until they arrive."""
        try:
            await self.ax_query()
        except Exception as exc:
            self.last_error = f"guard refresh: {type(exc).__name__}: {exc}"[:300]

    async def stop_for_guard(self):
        """The frame guard tripped: end Live and any running task now, so no
        further model call happens in this session."""
        self.last_error = f"frame guard tripped: {self.frame_guard.tripped}"
        await self.live_stop()
        await self.stop(False)

    async def live_act(self, lines):
        """Live tool `act`: the same path as MCP act (safety gate, modes)."""
        if self.job and not self.job.done():
            return ["busy: a delegated task is running (task stop to cancel it)"]
        self.validate_mode(self.mode)
        if self.live is not None and scripted(self.live.backend.name) and not self.scripted_ok(self.mode):
            return ["denied: " + DryRunOnly.MESSAGE]
        await self.fresh()
        self._active_input_revision = self.input_revision
        was_listening = self.status != "Working"
        await self.label("Working")
        if self.host_exec and was_listening:
            # Give Tauri WebView/Rust a brief tick to flip WS_EX_TRANSPARENT before SendInput clicks.
            await asyncio.sleep(0.025)
        try:
            return await self.brain().raw(lines)
        finally:
            await self.label("Listening")

    async def stop(self, notify=True):
        self.stopping = True
        self._cancel_live_reconnect()
        self.input_revision += 1
        self.audio.clear()
        tools = []
        if self.live is not None:
            raw_tools = self.live.cancel_tools()
            if isinstance(raw_tools, (list, tuple, set)):
                tools = [t for t in raw_tools if isinstance(t, asyncio.Future)]
        self.fresh_after = self.clock.now()
        for job in (self.transcription, self.job):
            if job and not job.done() and job != asyncio.current_task():
                job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        if tools:
            # Never hang emergency stop waiting for a stalled provider socket.
            await asyncio.wait(tools, timeout=2.0)
        if self.current:
            self.stopped.add(self.current)
            self.tasks.done(self.current)
            self.current = None
        self.active_brain = None
        if self._active_schedule_id:
            await self._finish_active_schedule(ok=False, note="已被手动暂停或停止")
        self.stopping = False
        if notify:
            await self.label("Paused")
            await self.publish_tasks()

    async def close(self):
        async with AsyncExitStack() as cleanup:
            self._cancel_live_reconnect()
            if self._scheduler_task and not self._scheduler_task.done():
                self._scheduler_task.cancel()
                await asyncio.gather(self._scheduler_task, return_exceptions=True)
                self._scheduler_task = None
            if self.telemetry:
                cleanup.callback(self.telemetry.close)
            if self._workspace is not None:
                cleanup.callback(self._workspace.close)
            cleanup.callback(self.tasks.close)
            if self.capture:
                cleanup.callback(self.capture.stop)
            if self.input_monitor:
                cleanup.callback(self.input_monitor.stop)
            cleanup.push_async_callback(self.live_stop, notify=False)
            await self.stop(False)

    async def call(self, op, **args):
        if self.local and op == "run_task":
            self.validate_mode(args.get("mode") or self.mode)
        if (
            self.local
            and op in ("observe", "run_task", "act", "decide")
            and not self.capture
        ):
            from ..capture.backends import make_backend
            from ..capture.capturer import Capturer
            from ..capture.displays import pick_display
            from ..capture.gate import ChangeGate

            self.capture = Capturer(
                make_backend("auto", self.cfg.exclude_bundle_ids),
                pick_display(self.cfg.display),
                self.clock,
                self.ring,
                fps=self.cfg.fps,
                max_edge=self.cfg.max_edge,
                jpeg_quality=self.cfg.jpeg_quality,
                gate=ChangeGate(self.cfg.change_threshold, self.cfg.heartbeat_s),
            ).start()
        if self.local and op in ("act", "decide") and not await self.ring.wait_first():
            raise ValueError("no screen frame")
        match op:
            case "observe":
                if not await self.ring.wait_first():
                    raise ValueError("no screen frame")
                f = self.ring.newest()
                return dict(
                    jpeg=f.b64(),
                    seq=f.seq,
                    label=self.status,
                    mode=self.mode,
                    tasks=await self.call("tasks"),
                )
            case "tasks":
                return [self.describe(t) for t in self.tasks.list()]
            case "task_status":
                return self.describe(self.tasks.get(args["id"]))
            case "set_mode":
                self.idle()
                self.validate_mode(args["mode"])
                self.mode = args["mode"]
                return dict(mode=self.mode)
            case "stop":
                await self.stop()
                return dict(stopped=True)
            case "run_task":
                return await self.start(**args)
            case "act":
                self.idle()
                self.validate_mode(self.mode)

                async def act():
                    await self.fresh()
                    return await self.brain().raw(args["lines"])

                self.job = asyncio.create_task(act())
                try:
                    return await self.job
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    raise ValueError("interrupted")
                finally:
                    await self.label("Listening")
            case "decide":
                answers = await get_decider(self.cfg.decider, self.cfg).decide(
                    [Question(**q) for q in args["questions"]],
                    images=self.ring.latest(),
                )
                return [asdict(a) for a in answers]
            case _:
                raise ValueError("unknown operation")

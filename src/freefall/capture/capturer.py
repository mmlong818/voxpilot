"""Continuous change-gated capture loop on a background thread."""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable

from PIL import Image

from ..clock import SessionClock
from ..types import DisplayGeometry, Frame
from .gate import ChangeGate, adaptive_max_edge, encode_jpeg
from .ring import FrameRing


def _default_fg_window_snapshot() -> dict | None:
    if sys.platform != "win32":
        return None
    try:
        from ..act.win32 import foreground_window_snapshot

        return foreground_window_snapshot()
    except Exception:
        return None


class Capturer:
    """Grabs the chosen display at up to `fps`, keeps changed (or heartbeat)
    frames, encodes them to JPEG and pushes them into a FrameRing."""

    def __init__(
        self,
        backend,
        display: DisplayGeometry,
        clock: SessionClock,
        ring: FrameRing | None = None,
        *,
        fps: float = 4.0,
        max_edge: int = 1280,
        jpeg_quality: int = 70,
        gate: ChangeGate | None = None,
        on_frame: Callable[[Frame], None] | None = None,
        mask_provider: Callable[[Image.Image, DisplayGeometry], list[tuple[int, int, int, int]]] | None = None,
        fg_window_provider: Callable[[], dict | None] | None = None,
        display_resolver: Callable[[dict | None], DisplayGeometry | None] | None = None,
        adaptive_resolution: bool = False,
        display_poll_s: float = 0.8,
    ):
        self.backend = backend
        self.display = display
        self.clock = clock
        self.ring = ring or FrameRing()
        self.fps = fps
        self.max_edge = max_edge
        self.jpeg_quality = jpeg_quality
        self.gate = gate or ChangeGate()
        self.on_frame = on_frame
        self.mask_provider = mask_provider
        self.fg_window_provider = fg_window_provider if fg_window_provider is not None else _default_fg_window_snapshot
        self.display_resolver = display_resolver
        self.adaptive_resolution = bool(adaptive_resolution)
        self.display_poll_s = max(0.1, float(display_poll_s))
        self._last_display_check = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stats = {
            "grabs": 0,
            "kept": 0,
            "errors": 0,
            "grab_ms": 0.0,
            "encode_ms": 0.0,
            "masked_frames": 0,
            "display_switches": 0,
        }
        self.last_error: str | None = None

    @staticmethod
    def _display_sig(d: DisplayGeometry) -> tuple:
        return (
            int(d.display_id),
            round(float(d.x), 1),
            round(float(d.y), 1),
            round(float(d.width_pt), 1),
            round(float(d.height_pt), 1),
            round(float(getattr(d, "dpi_scale", 1.0) or 1.0), 3),
        )

    def _maybe_refresh_display(self, fg_window: dict | None, *, force: bool = False) -> bool:
        if self.display_resolver is None:
            return False
        now_m = time.monotonic()
        if not force and (now_m - self._last_display_check) < self.display_poll_s:
            return False
        self._last_display_check = now_m
        try:
            resolved = self.display_resolver(fg_window)
        except Exception:
            return False
        if resolved is None:
            return False
        if self._display_sig(resolved) != self._display_sig(self.display):
            self.display = resolved
            self.gate.last_thumb = None
            self.gate.last_kept_t = None
            self.stats["display_switches"] += 1
            return True
        return False

    def refresh_display_now(self) -> Frame | None:
        """Immediately re-evaluate active display (for multi-monitor / hotplug switches) and grab if switched."""
        fg = None
        if self.fg_window_provider is not None:
            try:
                fg = self.fg_window_provider()
            except Exception:
                fg = None
        switched = self._maybe_refresh_display(fg, force=True)
        if switched:
            try:
                return self.capture_once(force_display_refresh=False)
            except Exception:
                return None
        return None

    def capture_once(self, *, force_display_refresh: bool = False) -> Frame | None:
        t = self.clock.now()
        t0 = time.monotonic()
        fg_window = None
        if self.fg_window_provider is not None:
            try:
                fg_window = self.fg_window_provider()
            except Exception:
                fg_window = None
        display_switched = self._maybe_refresh_display(fg_window, force=force_display_refresh)
        active_display = self.display
        eff_max_edge = (
            adaptive_max_edge(
                int(active_display.width_pt),
                int(active_display.height_pt),
                self.max_edge,
                dpi_scale=float(getattr(active_display, "dpi_scale", 1.0) or 1.0),
            )
            if self.adaptive_resolution
            else self.max_edge
        )
        img: Image.Image = self.backend.grab(active_display, eff_max_edge)
        masked_count = 0
        if self.mask_provider is not None:
            try:
                rects = self.mask_provider(img, active_display)
                if rects:
                    from ..privacy import mask_image_rects

                    img = mask_image_rects(img, rects)
                    masked_count = len(rects)
                    self.stats["masked_frames"] += 1
            except Exception:
                pass
        t1 = time.monotonic()
        self.stats["grabs"] += 1
        self.stats["grab_ms"] = round((t1 - t0) * 1000, 1)
        keep, changed, score = self.gate.check(img, t)
        newest = self.ring.newest()
        # Force a fresh observation frame whenever the foreground window identity changes
        # (e.g. sudden popup/dialog/focus switch) or the active monitor switched.
        fg_changed = display_switched
        if not fg_changed and fg_window is not None and newest is not None:
            prev_fg = newest.meta.get("fg_window")
            if isinstance(prev_fg, dict) and prev_fg.get("hwnd") and fg_window.get("hwnd"):
                if prev_fg.get("hwnd") != fg_window.get("hwnd"):
                    fg_changed = True
        if not keep and not fg_changed:
            # The screen still matches the newest kept frame: record that so the
            # observation clock measures real staleness, not gate hold time.
            if newest is not None:
                newest.meta["verified_t"] = t
            return None
        jpeg = encode_jpeg(img, self.jpeg_quality)
        self.stats["encode_ms"] = round((time.monotonic() - t1) * 1000, 1)
        self.stats["kept"] += 1
        meta = {
            "grab_ms": self.stats["grab_ms"],
            "encode_ms": self.stats["encode_ms"],
            "backend": self.backend.name,
            "masked_regions": masked_count,
            "display": int(active_display.display_id),
            "display_w": int(active_display.width_pt),
            "display_h": int(active_display.height_pt),
            "dpi_scale": round(float(getattr(active_display, "dpi_scale", 1.0) or 1.0), 3),
            "frame_w": img.width,
            "frame_h": img.height,
        }
        if fg_window is not None:
            meta["fg_window"] = fg_window
        frame = Frame(
            jpeg=jpeg,
            width=img.width,
            height=img.height,
            t=t,
            display=active_display,
            changed=changed or fg_changed,
            diff=round(score, 2),
            meta=meta,
        )
        self.ring.push(frame)
        if self.on_frame:
            self.on_frame(frame)
        return frame

    def _run(self) -> None:
        period = 1.0 / max(self.fps, 0.1)
        while not self._stop.is_set():
            start = time.monotonic()
            try:
                self.capture_once()
            except Exception as exc:  # keep capturing; surface the last error
                self.stats["errors"] += 1
                self.last_error = str(exc)
            elapsed = time.monotonic() - start
            self._stop.wait(max(0.0, period - elapsed))

    def start(self) -> "Capturer":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="freefall-capture", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None

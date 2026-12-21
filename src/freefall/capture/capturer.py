"""Continuous change-gated capture loop on a background thread."""
from __future__ import annotations

import sys
import threading
import time
from typing import Callable

from PIL import Image

from ..clock import SessionClock
from ..types import DisplayGeometry, Frame
from .gate import ChangeGate, encode_jpeg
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
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stats = {"grabs": 0, "kept": 0, "errors": 0, "grab_ms": 0.0, "encode_ms": 0.0, "masked_frames": 0}
        self.last_error: str | None = None

    def capture_once(self) -> Frame | None:
        t = self.clock.now()
        t0 = time.monotonic()
        fg_window = None
        if self.fg_window_provider is not None:
            try:
                fg_window = self.fg_window_provider()
            except Exception:
                fg_window = None
        img: Image.Image = self.backend.grab(self.display, self.max_edge)
        masked_count = 0
        if self.mask_provider is not None:
            try:
                rects = self.mask_provider(img, self.display)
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
        # (e.g. sudden popup/dialog/focus switch) even if pixel diff was small.
        fg_changed = False
        if fg_window is not None and newest is not None:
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
        }
        if fg_window is not None:
            meta["fg_window"] = fg_window
        frame = Frame(
            jpeg=jpeg,
            width=img.width,
            height=img.height,
            t=t,
            display=self.display,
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

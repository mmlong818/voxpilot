"""Pure-Pillow image helpers: downscale, JPEG encode and change gating."""
from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageStat

THUMB = (96, 60)


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Size with the long edge capped at max_edge, aspect kept, never upscaled."""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    s = max_edge / long_edge
    return max(1, round(width * s)), max(1, round(height * s))


def classify_display_profile(width: int, height: int, dpi_scale: float = 1.0) -> dict[str, object]:
    """Classify a display's aspect ratio and form factor (16:9, 4K, 21:9 ultrawide, 32:9 super-ultrawide, portrait)."""
    w = max(1, int(width))
    h = max(1, int(height))
    is_portrait = h > w
    ratio = (w / h) if w >= h else (h / w)
    if ratio >= 2.9:
        aspect = "32:9 超宽带鱼屏" if not is_portrait else "9:32 竖屏"
    elif ratio >= 2.05:
        aspect = "21:9 带鱼屏" if not is_portrait else "9:21 竖屏"
    elif abs(ratio - 16 / 9) <= 0.08:
        aspect = "9:16 竖屏" if is_portrait else "16:9"
    elif abs(ratio - 16 / 10) <= 0.06:
        aspect = "10:16 竖屏" if is_portrait else "16:10"
    elif abs(ratio - 3 / 2) <= 0.06:
        aspect = "2:3 竖屏" if is_portrait else "3:2"
    elif abs(ratio - 4 / 3) <= 0.07:
        aspect = "3:4 竖屏" if is_portrait else "4:3"
    else:
        aspect = f"{round(ratio, 2):g}:1" + (" 竖屏" if is_portrait else "")
    long_edge = max(w, h)
    short_edge = min(w, h)
    is_4k = long_edge >= 3200 and short_edge >= 1800
    is_ultrawide = (w / h) >= 2.05
    return {
        "aspect_label": aspect,
        "ratio": round(w / h, 3),
        "is_4k": is_4k,
        "is_ultrawide": is_ultrawide,
        "is_portrait": is_portrait,
        "dpi_scale": round(float(dpi_scale or 1.0), 4),
    }


def adaptive_max_edge(width: int, height: int, base_max_edge: int = 1600, dpi_scale: float = 1.0) -> int:
    """Choose a screen-adaptive long-edge cap that preserves crisp UI legibility across
    1080p, 2K, 4K, 21:9/32:9 ultrawide, and portrait monitors without blowing up image tokens.

    - Respects explicit small caps (`base_max_edge <= 1280`) unchanged.
    - Keeps standard 1080p / 1920x1200 monitors 1:1 native (zero downscale blur or drift).
    - Expands long-edge cap for 4K (2048px), 21:9 ultrawide (2400px), and 32:9 super-ultrawide
      (2880px) so vertical UI height is never crushed into unreadable 450px strips.
    """
    w = max(1, int(width))
    h = max(1, int(height))
    base = max(256, int(base_max_edge or 1600))
    if base <= 1280:
        return base
    long_edge = max(w, h)
    short_edge = min(w, h)
    ratio = long_edge / max(1, short_edge)
    if ratio >= 2.9:
        target = max(base, 2880)
    elif ratio >= 2.05:
        target = max(base, 2400)
    elif long_edge >= 3200 and short_edge >= 1800:
        target = max(base, 2048)
    else:
        target = max(base, 1920)
    # Keep total pixel count within ~2.65M px (~1080p–2K budget) so OpenAI `detail="original"`
    # stays fast and cost-efficient while keeping crisp coordinate fidelity.
    max_pixels = 2_650_000
    est_w, est_h = fit_size(w, h, target)
    if est_w * est_h > max_pixels:
        scale = (max_pixels / (w * h)) ** 0.5
        target = max(base, min(target, int(round(long_edge * scale))))
    return min(long_edge, target)


def adaptive_capture_size(
    width: int,
    height: int,
    base_max_edge: int = 1600,
    dpi_scale: float = 1.0,
) -> tuple[int, int]:
    """Compute the adaptive screenshot (width, height) for a display."""
    eff = adaptive_max_edge(width, height, base_max_edge, dpi_scale=dpi_scale)
    return fit_size(max(1, int(width)), max(1, int(height)), eff)


def downscale(img: Image.Image, max_edge: int) -> Image.Image:
    size = fit_size(img.width, img.height, max_edge)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.LANCZOS)


def encode_jpeg(img: Image.Image, quality: int = 84) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    # subsampling=0 (4:4:4) keeps small colored UI text & quota numbers razor sharp.
    img.save(buf, format="JPEG", quality=quality, subsampling=0, optimize=False)
    return buf.getvalue()


def encode_png(img: Image.Image) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


def thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(THUMB, Image.Resampling.BILINEAR)


def diff_score(a: Image.Image | None, b: Image.Image) -> float:
    """Mean absolute difference of two gray thumbnails, 0..255. None -> 255."""
    if a is None:
        return 255.0
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


class ChangeGate:
    """Keep a frame when it differs enough from the last kept frame, or when
    `heartbeat_s` has passed so the model never works from a stale view."""

    def __init__(self, threshold: float = 1.5, heartbeat_s: float = 2.0):
        self.threshold = threshold
        self.heartbeat_s = heartbeat_s
        self.last_thumb: Image.Image | None = None
        self.last_kept_t: float | None = None

    def check(self, img: Image.Image, t: float) -> tuple[bool, bool, float]:
        """Return (keep, changed, score)."""
        th = thumbnail(img)
        score = diff_score(self.last_thumb, th)
        changed = score >= self.threshold
        heartbeat = self.last_kept_t is None or (t - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            self.last_thumb = th
            self.last_kept_t = t
        return keep, changed, score

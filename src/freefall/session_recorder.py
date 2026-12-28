"""Automatic task session recorder with zero-dependency HTML5 replay & optional MP4 export.

Inspired by Skydive's `RecordedTaskWindows` (`Save task recordings` -> `~/Documents/VoxPilot/Recordings`):
- Samples privacy-masked frames from `FrameRing` alongside sanitized step captions during a task.
- Always saves a standalone interactive HTML5 replay player (scrub, play/pause, 0.5x/1x/2x speed,
  action timeline) that works on every Windows PC without extra codecs.
- Automatically also exports an `.mp4` video via `ffmpeg` when available on PATH.
"""
from __future__ import annotations

import base64
import html
import json
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from PIL import Image

from .checkpoint import sanitize_checkpoint_text

MAX_RECORDED_FRAMES = 180
MAX_RECORDED_EDGE = 960


def default_recordings_dir() -> Path:
    docs = Path.home() / "Documents"
    base = docs if docs.exists() else Path.home()
    return base / "VoxPilot" / "Recordings"


def _slugify(title: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(title or "").strip())
    cleaned = cleaned.strip("_")[:36]
    return cleaned or "task"


def _downscale_jpeg(jpeg: bytes, max_edge: int = MAX_RECORDED_EDGE, quality: int = 72) -> bytes:
    try:
        with Image.open(BytesIO(jpeg)) as im:
            w, h = im.size
            if max(w, h) <= max_edge:
                return jpeg
            scale = max_edge / max(w, h)
            resized = im.convert("RGB").resize(
                (max(1, round(w * scale)), max(1, round(h * scale))),
                Image.Resampling.LANCZOS,
            )
            out = BytesIO()
            resized.save(out, format="JPEG", quality=quality, optimize=True)
            return out.getvalue()
    except Exception:
        return jpeg


@dataclass
class RecordedFrame:
    t_rel: float
    jpeg: bytes
    caption: str = ""


@dataclass
class RecordingArtifact:
    id: str
    task_id: str
    title: str
    html_path: str
    mp4_path: str = ""
    frame_count: int = 0
    duration_s: float = 0.0
    created_at: float = field(default_factory=time.time)


class TaskSessionRecorder:
    """In-memory bounded recorder attached to one running task."""

    def __init__(
        self,
        *,
        task_id: str,
        title: str,
        out_dir: Path | str | None = None,
        max_frames: int = MAX_RECORDED_FRAMES,
    ) -> None:
        self.id = f"rec_{secrets.token_hex(5)}"
        self.task_id = str(task_id)
        self.title = sanitize_checkpoint_text(title, limit=160) or "VoxPilot Task"
        self.out_dir = Path(out_dir) if out_dir else default_recordings_dir()
        self.max_frames = max(2, int(max_frames))
        self.started_at = time.time()
        self.frames: list[RecordedFrame] = []
        self._last_seq: int | None = None

    def capture_frame(self, frame, *, caption: str = "") -> bool:
        """Append one privacy-masked frame if new or explicitly captioned."""
        if frame is None or not getattr(frame, "jpeg", None):
            return False
        if len(self.frames) >= self.max_frames:
            return False
        seq = getattr(frame, "seq", None)
        clean_caption = sanitize_checkpoint_text(caption, limit=180)
        if seq is not None and seq == self._last_seq and not clean_caption:
            return False
        self._last_seq = seq
        jpeg = _downscale_jpeg(bytes(frame.jpeg))
        t_rel = round(max(0.0, time.time() - self.started_at), 2)
        self.frames.append(RecordedFrame(t_rel=t_rel, jpeg=jpeg, caption=clean_caption))
        return True

    def _try_export_mp4(self, mp4_path: Path) -> bool:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg or len(self.frames) < 2:
            return False
        try:
            with tempfile.TemporaryDirectory(prefix="voxpilot_rec_") as td:
                tdir = Path(td)
                for idx, rf in enumerate(self.frames):
                    (tdir / f"frame_{idx:05d}.jpg").write_bytes(rf.jpeg)
                duration = max(1.0, self.frames[-1].t_rel)
                fps = max(0.5, min(6.0, len(self.frames) / duration))
                cmd = [
                    ffmpeg,
                    "-y",
                    "-framerate",
                    f"{fps:.2f}",
                    "-i",
                    str(tdir / "frame_%05d.jpg"),
                    "-vf",
                    "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    str(mp4_path),
                ]
                proc = subprocess.run(cmd, capture_output=True, timeout=25, check=False)
                return proc.returncode == 0 and mp4_path.is_file() and mp4_path.stat().st_size > 0
        except Exception:
            return False

    def save(self, *, status: str = "done", summary: str = "") -> RecordingArtifact | None:
        if not self.frames:
            return None
        self.out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(self.started_at))
        base = f"voxpilot_{stamp}_{_slugify(self.title)}"
        html_path = self.out_dir / f"{base}.html"
        mp4_path = self.out_dir / f"{base}.mp4"

        payload = [
            {
                "t": rf.t_rel,
                "caption": rf.caption,
                "img": "data:image/jpeg;base64," + base64.b64encode(rf.jpeg).decode("ascii"),
            }
            for rf in self.frames
        ]
        safe_title = html.escape(self.title)
        safe_summary = html.escape(sanitize_checkpoint_text(summary or status, limit=240))
        data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

        doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>VoxPilot 任务回放 · {safe_title}</title>
<style>
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,sans-serif; background:#0f172a; color:#f8fafc; }}
  .wrap {{ max-width:1080px; margin:0 auto; padding:18px; }}
  header {{ display:flex; justify-content:space-between; align-items:center; gap:12px; margin-bottom:12px; }}
  h1 {{ font-size:18px; margin:0; }}
  .meta {{ font-size:13px; color:#94a3b8; }}
  .stage {{ background:#020617; border:1px solid #1e293b; border-radius:12px; overflow:hidden; text-align:center; }}
  .stage img {{ max-width:100%; max-height:68vh; display:block; margin:0 auto; }}
  .caption {{ padding:10px 14px; background:#1e293b; font-size:14px; min-height:22px; text-align:left; }}
  .controls {{ display:flex; align-items:center; gap:10px; margin-top:12px; flex-wrap:wrap; }}
  button {{ background:#2563eb; color:#fff; border:none; border-radius:8px; padding:7px 14px; cursor:pointer; font-size:13px; }}
  button.sec {{ background:#334155; }}
  input[type=range] {{ flex:1; min-width:180px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>VoxPilot 任务过程回放：{safe_title}</h1>
      <div class="meta">状态：{safe_summary} · 共 {len(self.frames)} 帧</div>
    </div>
  </header>
  <div class="stage">
    <img id="frame" alt="Recorded frame" />
    <div id="caption" class="caption"></div>
  </div>
  <div class="controls">
    <button id="playBtn" type="button">播放 / 暂停</button>
    <button id="speedBtn" class="sec" type="button">1x</button>
    <input id="scrub" type="range" min="0" max="{max(0, len(self.frames) - 1)}" value="0" />
    <span id="counter" class="meta"></span>
  </div>
</div>
<script>
const FRAMES = {data_json};
let idx = 0, playing = true, speed = 1, timer = null;
const img = document.getElementById('frame');
const cap = document.getElementById('caption');
const scrub = document.getElementById('scrub');
const counter = document.getElementById('counter');
function render(i) {{
  idx = Math.max(0, Math.min(FRAMES.length - 1, i));
  const f = FRAMES[idx];
  img.src = f.img;
  cap.textContent = f.caption ? `[${{f.t.toFixed(1)}}s] ${{f.caption}}` : `[${{f.t.toFixed(1)}}s] 画面变化`;
  scrub.value = String(idx);
  counter.textContent = `${{idx + 1}} / ${{FRAMES.length}} (${{f.t.toFixed(1)}}s)`;
}}
function schedule() {{
  clearTimeout(timer);
  if (!playing || FRAMES.length <= 1) return;
  const nextIdx = (idx + 1) % FRAMES.length;
  const dt = nextIdx === 0 ? 1200 : Math.max(220, Math.min(1800, (FRAMES[nextIdx].t - FRAMES[idx].t) * 1000));
  timer = setTimeout(() => {{ render(nextIdx); schedule(); }}, dt / speed);
}}
document.getElementById('playBtn').onclick = () => {{ playing = !playing; schedule(); }};
document.getElementById('speedBtn').onclick = (e) => {{
  speed = speed === 1 ? 2 : speed === 2 ? 0.5 : 1;
  e.target.textContent = speed + 'x';
  schedule();
}};
scrub.oninput = (e) => {{ playing = false; render(Number(e.target.value)); }};
window.addEventListener('keydown', (e) => {{
  if (e.code === 'Space') {{ e.preventDefault(); playing = !playing; schedule(); }}
  if (e.code === 'ArrowRight') {{ playing = false; render(idx + 1); }}
  if (e.code === 'ArrowLeft') {{ playing = false; render(idx - 1); }}
}});
render(0);
schedule();
</script>
</body>
</html>
"""
        html_path.write_text(doc, encoding="utf-8")
        has_mp4 = self._try_export_mp4(mp4_path)
        duration = round(max(0.1, self.frames[-1].t_rel), 1)
        return RecordingArtifact(
            id=self.id,
            task_id=self.task_id,
            title=self.title,
            html_path=str(html_path),
            mp4_path=str(mp4_path) if has_mp4 else "",
            frame_count=len(self.frames),
            duration_s=duration,
            created_at=self.started_at,
        )

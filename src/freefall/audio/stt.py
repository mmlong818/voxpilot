"""Pluggable speech-to-text. Specs:

  openai:<model>      OpenAI /v1/audio/transcriptions (e.g. gpt-4o-mini-transcribe)
  groq:<model>        any OpenAI-compatible transcription endpoint via base_urls
  gemini:<model>      Google Gemini generateContent with inline WAV audio
  fake:<text>         returns fixed text (tests)
"""
from __future__ import annotations

import array
import base64
import io
import math
import re
import time
import wave
from typing import Protocol

import httpx

from ..config import Config, split_spec
from ..providers._http import _safe_error_text, client

# Known Whisper / gpt-4o-mini-transcribe phantom hallucinations emitted on silence,
# mouse clicks, or trailing background noise.
_HALLUCINATION_EXACT = frozenset({
    "谢谢观看", "感谢观看", "感谢收看", "谢谢收看", "感谢大家的观看", "谢谢大家的观看",
    "请订阅", "请点赞", "点赞订阅", "请不吝点赞", "订阅转发", "打赏支持明镜与点点栏目",
    "字幕由amara.org社区提供", "字幕由", "字幕提供", "中文字幕",
    "thank you for watching", "thanks for watching", "thank you.", "thanks.",
    "subscribe", "please subscribe", "amara.org", "mbc", "mbc 뉴스",
    "ご視聴ありがとうございました", "チャンネル登録よろしくお願いします",
    "you", "bye", "bye.", "okay.", "um", "uh", "...",
})
_HALLUCINATION_TAIL_RE = re.compile(
    r"(?:[\s，。！？,!.、]*(?:"
    r"谢谢观看|感谢观看|感谢收看|谢谢收看|感谢大家的观看|谢谢大家的观看"
    r"|请不吝点赞.*|请点赞.*|请订阅.*|订阅转发.*|打赏支持.*"
    r"|字幕由[^\s，。！？]*|中文字幕|字幕提供[^\s，。！？]*"
    r"|thank you for watching[.!]?|thanks for watching[.!]?|please subscribe[.!]?"
    r"|subtitles by [^\n]+|amara\.org"
    r"))+$",
    re.IGNORECASE,
)


def clean_transcript(text: str) -> str:
    """Remove known Whisper / gpt-4o-mini-transcribe silence hallucinations."""
    s = (text or "").strip()
    if not s:
        return ""
    s = _HALLUCINATION_TAIL_RE.sub("", s).strip()
    norm = re.sub(r"[\s，。！？,!.…~～]+$", "", s).strip().lower()
    if not norm or norm in _HALLUCINATION_EXACT:
        return ""
    return s


def trim_silence_pcm16(
    pcm: bytes,
    rate: int,
    *,
    threshold: float = 0.008,
    min_voiced_ms: float = 60.0,
    pad_ms: float = 220.0,
) -> bytes:
    """Strip leading/trailing silence from 16-bit mono PCM; return b'' if too little speech."""
    if not pcm or rate <= 0:
        return b""
    even = len(pcm) // 2 * 2
    if even < 2:
        return b""
    samples = array.array("h")
    samples.frombytes(pcm[:even])
    frame_len = max(1, int(rate * 0.02))  # 20 ms frames
    voiced_indices: list[int] = []
    n_frames = len(samples) // frame_len
    for i in range(n_frames):
        seg = samples[i * frame_len : (i + 1) * frame_len]
        rms = math.sqrt(sum(x * x for x in seg) / len(seg)) / 32768.0
        if rms >= threshold:
            voiced_indices.append(i)
    if not voiced_indices:
        return b""
    voiced_ms = len(voiced_indices) * 20.0
    if voiced_ms < min_voiced_ms:
        return b""
    pad_frames = max(1, int(pad_ms / 20.0))
    start_f = max(0, voiced_indices[0] - pad_frames)
    end_f = min(n_frames, voiced_indices[-1] + 1 + pad_frames)
    return pcm[start_f * frame_len * 2 : end_f * frame_len * 2]


class STT(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, rate: int) -> str: ...


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class OpenAITranscription:
    def __init__(self, model: str, api_key: str | None, base_url: str, vendor: str = "openai"):
        self.model = model
        self.name = f"{vendor}:{model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key:
            raise RuntimeError(f"no API key for STT {self.name}")
        trimmed = trim_silence_pcm16(pcm, rate)
        if not trimmed:
            self.last_ms = 0.0
            return ""
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/audio/transcriptions",
            headers={"authorization": f"Bearer {self._key}"},
            data={
                "model": self.model,
                "response_format": "json",
                "language": "zh",
                "prompt": "请使用简体中文准确转写电脑语音控制指令，保留英文软件名与阿拉伯数字，例如：打开计算器、关闭网易云音乐、打开网龙99U、点击播放按钮、向下滚动。",
            },
            files={"file": ("audio.wav", pcm_to_wav(trimmed, rate), "audio/wav")},
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {resp.text[:200]}")
        return clean_transcript(resp.json().get("text") or "")


class GeminiTranscription:
    _PROMPT = (
        "Transcribe this audio verbatim. Return only the spoken words, "
        "or an empty string if there is no speech."
    )

    def __init__(self, model: str, api_key: str | None, base_url: str):
        self.model = (model or "gemini-3.5-flash-lite").removeprefix("models/")
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key:
            raise RuntimeError(f"no API key for STT {self.name}")
        audio_b64 = base64.b64encode(pcm_to_wav(pcm, rate)).decode("ascii")
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "audio/wav", "data": audio_b64}},
                        {"text": self._PROMPT},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
        }
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/models/{self.model}:generateContent",
            headers={"x-goog-api-key": self._key, "content-type": "application/json"},
            json=payload,
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {_safe_error_text(resp.content, 200)}")
        parts = [
            part.get("text", "")
            for cand in resp.json().get("candidates", [])
            for part in cand.get("content", {}).get("parts", [])
            if part.get("text") and not part.get("thought")
        ]
        return "".join(parts).strip()


class FakeSTT:
    def __init__(self, text: str = ""):
        self.text = text
        self.name = "fake"
        self.calls = 0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.calls += 1
        # Partial transcripts grow with audio length, like a real recognizer.
        words = self.text.split()
        secs = len(pcm) / 2 / rate
        n = max(1, min(len(words), int(secs * 3)))
        return " ".join(words[:n])


def make_stt(spec: str, config: Config) -> STT:
    vendor, model = split_spec(spec)
    if vendor == "fake":
        return FakeSTT(model)
    if vendor in {"openai", "groq", "openai-compatible"}:
        return OpenAITranscription(model, config.api_key(vendor), config.base_url(vendor), vendor)
    if vendor == "gemini":
        return GeminiTranscription(model, config.api_key("gemini"), config.base_url("gemini"))
    raise ValueError(f"unknown STT {spec!r}")

"""OpenAI GPT-Live-1.2 full-duplex live voice + Responses delegation backend (`v1/live/sessions`).

Connects over OpenAI's official primary Live WebSocket (`wss://api.openai.com/v1/live/sessions`):
- `gpt-live-1.2` manages natural full-duplex spoken conversation (listening while speaking,
  instant barge-in, 24 kHz PCM16 audio in/out, low-latency transcripts).
- Screen frames are pushed as `response.item.create` visual context for the delegated
  vision-capable Responses model (`gpt-6.1-terra` by default), while lightweight active-app
  changes go to `gpt-live-1.2` via `session.thinking.append`.
- Delegated tool calls (`act`, `find`, `check`, `say`, `task`) execute locally through
  VoxPilot's SafetyGate + NOCA scope controls, returning results via `response.item.create`
  (`function_call_output`) + `response.create`.
"""
from __future__ import annotations

import asyncio
import base64
import json
import ssl
import uuid
from typing import Any, AsyncIterator, Sequence

import certifi
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from ..config import ws_proxy
from ..providers.base import ProviderError
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage, resample_pcm16

VOICE_CONVERSATION_PROMPT = (
    "You are VoxPilot, a concise full-duplex desktop voice assistant. "
    "Reply naturally and briefly (a few words) in the user's language (Chinese if they speak Chinese), "
    "never read out coordinates, and immediately delegate any request to inspect the screen, "
    "open an app, click, type, or automate desktop tasks to the backend agent."
)


def _usage_from_response(u: dict[str, Any]) -> Usage:
    i = u.get("input_tokens_details") or u.get("input_token_details") or {}
    o = u.get("output_tokens_details") or u.get("output_token_details") or {}
    out = Usage(
        in_text=int(i.get("text_tokens") or u.get("input_tokens") or 0),
        in_audio=int(i.get("audio_tokens") or 0),
        in_image=int(i.get("image_tokens") or 0),
        out_text=int(o.get("text_tokens") or u.get("output_tokens") or 0),
        out_audio=int(o.get("audio_tokens") or 0),
    )
    return out


class OpenAILiveBackend:
    """OpenAI `v1/live/sessions` backend for `gpt-live-1.2` (full-duplex voice + Responses delegation)."""

    max_fps = 0.5  # push fresh screen frames to the vision Responses context without spamming
    audio_rate = 24_000
    prefers_crops = False
    vendor = "openai"

    def __init__(
        self,
        model: str = "gpt-live-1.2",
        *,
        api_key: str | None,
        base_url: str = "https://api.openai.com/v1",
        backend_model: str = "gpt-6.1-terra",
        voice: str = "marin",
        speech_eagerness: str = "medium",
        startup_timeout_s: float = 12.0,
        silence_ms: int = 300,  # accepted for LiveBackend create() signature parity
    ):
        if not api_key:
            raise ProviderError(f"no {self.vendor} API key")
        self.model = model or "gpt-live-1.2"
        self.name = f"openai-live:{self.model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.backend_model = backend_model or "gpt-6.1-terra"
        self.voice = voice or "marin"
        self.speech_eagerness = speech_eagerness or "medium"
        self.startup_timeout_s = startup_timeout_s
        self.silence_ms = silence_ms
        self._ws = None
        self._cm = None
        self._lock = asyncio.Lock()
        self._pending_audio = b""
        self._emitted_calls: set[str] = set()
        self._buffered_events: list[dict[str, Any]] = []
        self._last_app_note: str = ""
        self.session_id: str | None = None
        self.final_usage: dict[str, Any] | None = None
        self.frames_sent = 0
        self.muted = False

    def url(self) -> str:
        # Primary Live WebSocket takes NO query parameters per OpenAI docs.
        return self.base_url.replace("https://", "wss://", 1) + "/live/sessions"

    def session_start_payload(self, system: str, tools: Sequence[ToolSpec]) -> dict[str, Any]:
        return {
            "type": "session.start",
            "event_id": f"evt_start_{uuid.uuid4().hex[:10]}",
            "session": {
                "model": self.model,
                "instructions": VOICE_CONVERSATION_PROMPT,
                "speech_eagerness": self.speech_eagerness,
                "audio": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "output": {"voice": self.voice},
                },
                "delegation": {
                    "type": "responses",
                    "responses": {
                        "model": self.backend_model,
                        "instructions": system,
                        "tools": [
                            {
                                "type": "function",
                                "name": t.name,
                                "description": t.description,
                                "parameters": t.parameters,
                            }
                            for t in tools
                        ],
                        "tool_choice": "auto",
                    },
                },
            },
        }

    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        url = self.url()
        self._cm = connect(
            url,
            ssl=ssl.create_default_context(cafile=certifi.where()),
            additional_headers={"Authorization": f"Bearer {self._key}"},
            max_size=16 << 20,
            proxy=ws_proxy(url),
        )
        self._ws = await self._cm.__aenter__()
        self._pending_audio = b""
        self._emitted_calls.clear()
        self._buffered_events.clear()
        self._last_app_note = ""
        self.session_id = None
        self.final_usage = None
        self.muted = False

        await self._send(self.session_start_payload(system, tools))
        # Official protocol: MUST wait for `session.started` before sending audio or commands.
        deadline = asyncio.get_running_loop().time() + self.startup_timeout_s
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                await self.close()
                raise ProviderError(f"{self.model} session.started timed out")
            try:
                raw = await asyncio.wait_for(self._ws.recv(), timeout=remaining)
            except ConnectionClosed as exc:
                await self.close()
                raise ProviderError(f"{self.model} closed before session.started ({exc.code})") from None
            ev = json.loads(raw)
            kind = ev.get("type", "")
            if kind == "session.started":
                sess = ev.get("session") or {}
                self.session_id = str(sess.get("id") or "")
                return
            if kind == "error":
                err = ev.get("error") or {}
                msg = str(err.get("message") or err.get("code") or "session.start rejected")
                await self.close()
                raise ProviderError(msg)
            self._buffered_events.append(ev)

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise ProviderError("GPT-Live WebSocket is not connected")
        async with self._lock:
            await self._ws.send(json.dumps(payload))

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        if not pcm or self.muted:
            return
        aligned = self._pending_audio + resample_pcm16(pcm, rate, 24000)
        complete = len(aligned) - (len(aligned) % 2)
        self._pending_audio = aligned[complete:]
        if complete > 0:
            await self._send(
                {
                    "type": "session.input_audio.append",
                    "audio": base64.b64encode(aligned[:complete]).decode("ascii"),
                }
            )

    async def mute_input(self) -> None:
        if not self.muted and self._ws is not None:
            self.muted = True
            await self._send({"type": "session.input_audio.mute"})

    async def unmute_input(self) -> None:
        if self.muted and self._ws is not None:
            self.muted = False
            await self._send({"type": "session.input_audio.unmute"})

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        content: list[dict[str, Any]] = []
        fg = frame.meta.get("fg_window") if isinstance(frame.meta, dict) else None
        app_name = str(fg.get("app") or "").strip() if isinstance(fg, dict) else ""
        label = note or (f"Current desktop screen ({frame.width}x{frame.height}, active app: {app_name})" if app_name else f"Current desktop screen ({frame.width}x{frame.height})")
        content.append({"type": "input_text", "text": label})
        content.append(
            {
                "type": "input_image",
                "image_url": f"data:{frame.mime};base64,{frame.b64()}",
                "detail": "auto",
            }
        )
        # Queue the latest screen image on the Responses delegation context (official pattern).
        await self._send(
            {
                "type": "response.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": content,
                },
            }
        )
        if app_name and app_name != self._last_app_note:
            self._last_app_note = app_name
            await self._send(
                {
                    "type": "session.thinking.append",
                    "delegation_id": None,
                    "content": f"User's active desktop app is now: {app_name}",
                }
            )
        self.frames_sent += 1
        return True

    async def send_text(self, text: str) -> None:
        # Speakable proactive update (e.g. delegated task finished) via session.commentary.append.
        await self._send(
            {
                "type": "session.commentary.append",
                "delegation_id": None,
                "content": text,
            }
        )

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        await self._send(
            {
                "type": "response.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": json.dumps(result, ensure_ascii=False),
                },
            }
        )
        await self._send({"type": "response.create"})

    def _parse_event(self, ev: dict[str, Any]) -> list[LiveEvent]:
        kind = ev.get("type", "")
        if kind == "session.output_audio.delta":
            delta = ev.get("delta", "")
            return [LiveEvent("audio_out", audio=base64.b64decode(delta))] if delta else []
        if kind == "session.input_transcript.delta":
            return [LiveEvent("transcript_in", text=ev.get("delta", ""))]
        if kind in ("session.input_transcript.done", "session.input_transcript.completed"):
            return [LiveEvent("transcript_in", text=ev.get("transcript") or ev.get("text") or "", final=True)]
        if kind == "session.output_transcript.delta":
            return [LiveEvent("transcript_out", text=ev.get("delta", ""))]
        if kind in ("session.output_transcript.done", "session.output_transcript.completed"):
            return [LiveEvent("turn_complete")]
        if kind in ("session.input_audio.speech_started", "session.resumed"):
            return [LiveEvent("activity", active=True)]
        if kind == "session.input_audio.speech_stopped":
            return [LiveEvent("activity", active=False)]
        if kind == "session.closed":
            if isinstance(ev.get("usage"), dict):
                self.final_usage = ev["usage"]
            return [LiveEvent("closed")]
        if kind == "error":
            err = ev.get("error") or {}
            return [LiveEvent("error", text=str(err.get("message") or err.get("code") or "live error"))]
        if kind == "response.event":
            inner = ev.get("event")
            if not isinstance(inner, dict):
                return []
            ikind = inner.get("type", "")
            if ikind == "response.output_item.done":
                item = inner.get("item") or {}
                if item.get("type") == "function_call":
                    cid = str(item.get("call_id") or item.get("id") or "")
                    if cid and cid not in self._emitted_calls:
                        self._emitted_calls.add(cid)
                        raw_args = item.get("arguments") or "{}"
                        try:
                            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                        except ValueError:
                            args = {"_raw": raw_args}
                        return [LiveEvent("tool_call", call_id=cid, name=str(item.get("name") or ""), args=args)]
            elif ikind == "response.function_call_arguments.done":
                cid = str(inner.get("call_id") or "")
                if cid and cid not in self._emitted_calls:
                    self._emitted_calls.add(cid)
                    raw_args = inner.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except ValueError:
                        args = {"_raw": raw_args}
                    return [LiveEvent("tool_call", call_id=cid, name=str(inner.get("name") or ""), args=args)]
            elif ikind in ("response.completed", "response.done"):
                resp = inner.get("response") or {}
                out: list[LiveEvent] = []
                if isinstance(resp.get("usage"), dict):
                    out.append(LiveEvent("usage", usage=_usage_from_response(resp["usage"])))
                out.append(LiveEvent("turn_complete"))
                return out
        return []

    async def events(self) -> AsyncIterator[LiveEvent]:
        while self._buffered_events:
            ev = self._buffered_events.pop(0)
            for out in self._parse_event(ev):
                yield out
                if out.kind == "closed":
                    return
        while True:
            if self._ws is None:
                yield LiveEvent("closed")
                return
            try:
                ev = json.loads(await self._ws.recv())
            except ConnectionClosed as exc:
                yield LiveEvent("error", text=f"closed ({exc.code})")
                yield LiveEvent("closed")
                return
            for out in self._parse_event(ev):
                yield out
                if out.kind == "closed":
                    return

    async def close(self) -> None:
        ws, cm = self._ws, self._cm
        self._ws = None
        self._cm = None
        if ws is not None and self.session_id:
            try:
                await ws.send(json.dumps({"type": "session.close"}))
            except Exception:
                pass
        if cm is not None:
            try:
                await cm.__aexit__(None, None, None)
            except Exception:
                pass


def create(model: str, config, **kw) -> OpenAILiveBackend:
    # Delegate Responses backend to the user's configured OpenAI planner (default gpt-6.1-terra).
    planner = getattr(config, "provider", "") or ""
    vendor, _, pmodel = planner.partition(":")
    backend_model = pmodel.strip() if vendor.strip().lower() in ("openai", "openai-responses") and pmodel.strip() else "gpt-6.1-terra"
    return OpenAILiveBackend(
        model or "gpt-live-1.2",
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
        backend_model=backend_model,
        **kw,
    )

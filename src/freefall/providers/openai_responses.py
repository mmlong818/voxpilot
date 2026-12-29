"""Stream text commands from the OpenAI Responses SSE endpoint."""

import base64
import json
import os
from dataclasses import asdict

import httpx

from . import _http
from .base import Frame, Message, ProviderError, StreamTiming


def _supports_original_detail(model: str) -> bool:
    m = (model or "").strip().lower()
    return m.startswith(("gpt-6", "gpt-5.4", "gpt-5.5", "gpt-5.6")) or any(
        tok in m for tok in ("terra", "sol", "astra", "luna")
    )


def image_part(frame: Frame, *, model: str = ""):
    raw = frame.jpeg
    mime = "image/png" if raw.startswith(b"\x89PNG") else "image/jpeg"
    data = base64.b64encode(raw).decode("ascii")
    part = {"type": "input_image", "image_url": f"data:{mime};base64," + data}
    if model:
        if _supports_original_detail(model):
            part["detail"] = "original"
        else:
            part["detail"] = "high"
    elif (getattr(frame, "label", "") or "").startswith("inspect"):
        part["detail"] = "high"
    return part


def inputs(messages, images, *, model: str = ""):
    items = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not items or items[-1]["role"] != "user":
            items.append({"role": "user", "content": ""})
        text = items[-1]["content"]
        parts = [{"type": "input_text", "text": text}] if text else []
        items[-1]["content"] = parts + [image_part(f, model=model) for f in images]
    return items


_VALID_EFFORTS = frozenset({"none", "minimal", "low", "medium", "high", "xhigh", "max"})


def _supports_reasoning(model: str) -> bool:
    m = (model or "").strip().lower()
    return m.startswith(("gpt-6", "gpt-5", "o1", "o3", "o4")) or any(
        tok in m for tok in ("terra", "luna", "sol", "astra")
    )


def normalize_reasoning_effort(model: str, effort: str | None) -> str | None:
    if not effort or not _supports_reasoning(model):
        return None
    e = effort.strip().lower()
    if e not in _VALID_EFFORTS:
        return None
    if e == "none":
        m = model.strip().lower()
        if "sol" in m or "astra" in m or m.startswith(("o1", "o3", "o4")):
            return "low"
    return e


class OpenAIResponses:
    supports_images = True
    supports_audio_in = False

    def __init__(
        self,
        model="gpt-6.1-terra",
        *,
        api_key=None,
        base_url="https://api.openai.com/v1",
        reasoning_effort: str | None = None,
    ):
        self.model = model
        self.name = f"openai:{model}"
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.reasoning_effort = normalize_reasoning_effort(model, reasoning_effort)

    async def stream(
        self, messages: list[Message], *, images=(), tools=(), max_tokens=800
    ):
        self.timing = StreamTiming()
        body = {
            "model": self.model,
            "input": inputs(messages, images, model=self.model),
            "stream": True,
            "store": False,
            "max_output_tokens": max_tokens,
        }
        if self.reasoning_effort:
            body["reasoning"] = {"effort": self.reasoning_effort}
        if tools:
            body["tools"] = [{"type": "function", **asdict(t)} for t in tools]
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("no OpenAI API key (set OPENAI_API_KEY)")
        yielded = False
        for attempt in range(2):
            client = _http.client(self.base_url)
            try:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/responses",
                    headers={"Authorization": f"Bearer {key}"},
                    json=body,
                ) as response:
                    self.timing.mark_headers()
                    if not response.is_success:
                        detail = ""
                        try:
                            payload = json.loads((await response.aread()).decode("utf-8", "replace"))
                            err_obj = payload.get("error") if isinstance(payload, dict) else None
                            if isinstance(err_obj, dict) and err_obj.get("message"):
                                detail = f": {str(err_obj['message'])[:160]}"
                        except Exception:
                            pass
                        raise ProviderError(
                            f"OpenAI Responses ({self.model} @ {httpx.URL(self.base_url).host}): HTTP {response.status_code}{detail}"
                        )
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            self.timing.mark_done()
                            return
                        event = json.loads(data)
                        kind = event["type"]
                        if kind == "response.output_text.delta":
                            self.timing.mark_token()
                            yielded = True
                            yield event["delta"]
                        elif kind == "response.completed":
                            self.timing.mark_done()
                            usage = event["response"].get("usage") or {}
                            self.timing.input_tokens = usage.get("input_tokens")
                            self.timing.output_tokens = usage.get("output_tokens")
                            return
                        elif kind == "response.incomplete" and yielded:
                            self.timing.mark_done()
                            return
                        elif kind in (
                            "error",
                            "response.failed",
                            "response.incomplete",
                            "response.refusal.done",
                        ):
                            raise ProviderError(f"OpenAI Responses ({self.model}): {kind}")
                    raise ProviderError(f"Responses stream ended prematurely ({self.model})")
            except httpx.TransportError:
                if yielded or attempt > 0:
                    raise
                await _http.reset(self.base_url)
                self.timing = StreamTiming()


def create(model, config):
    return OpenAIResponses(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
        reasoning_effort=getattr(config, "reasoning_effort", "") or None,
    )

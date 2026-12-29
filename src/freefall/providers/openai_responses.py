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
        computer_use: bool = False,
    ):
        self.model = model
        self.name = f"openai:{model}"
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.reasoning_effort = normalize_reasoning_effort(model, reasoning_effort)
        self.computer_use = bool(computer_use)

    @property
    def uses_native_computer_tool(self) -> bool:
        return bool(self.computer_use)

    async def stream(
        self, messages: list[Message], *, images=(), tools=(), max_tokens=800
    ):
        from .openai_computer_use import (
            OPENAI_COMPUTER_TOOLS,
            computer_call_item_to_lines,
            extract_message_text,
            finalize_text_as_commands,
            function_call_item_to_lines,
            should_fallback_from_computer_tool,
        )

        self.timing = StreamTiming()
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("no OpenAI API key (set OPENAI_API_KEY)")

        fw = int(images[-1].width) if images else 1280
        fh = int(images[-1].height) if images else 720
        yielded = False
        transport_retries = 0
        cua_fallback_done = False

        active_messages = list(messages)
        while True:
            native_cua = bool(self.computer_use) and not tools
            body = {
                "model": self.model,
                "input": inputs(active_messages, images, model=self.model),
                "stream": True,
                "store": False,
                "max_output_tokens": max_tokens,
            }
            if self.reasoning_effort:
                body["reasoning"] = {"effort": self.reasoning_effort}
            if native_cua:
                body["tools"] = list(OPENAI_COMPUTER_TOOLS)
                body["truncation"] = "auto"
            elif tools:
                body["tools"] = [{"type": "function", **asdict(t)} for t in tools]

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
                        raw_err = ""
                        try:
                            raw_err = (await response.aread()).decode("utf-8", "replace")
                            payload = json.loads(raw_err)
                            err_obj = payload.get("error") if isinstance(payload, dict) else None
                            if isinstance(err_obj, dict) and err_obj.get("message"):
                                detail = f": {str(err_obj['message'])[:160]}"
                        except Exception:
                            pass
                        if (
                            native_cua
                            and not yielded
                            and not cua_fallback_done
                            and should_fallback_from_computer_tool(response.status_code, detail or raw_err)
                        ):
                            self.computer_use = False
                            cua_fallback_done = True
                            self.timing = StreamTiming()
                            # If the caller sent the native computer-tool system prompt, swap cleanly
                            # to the text-command grammar so this very turn still emits valid commands.
                            if (
                                active_messages
                                and active_messages[0].role == "system"
                                and "native `computer` tool" in active_messages[0].content
                            ):
                                from ..brain.prompt import system_prompt

                                active_messages = [Message("system", system_prompt("pixels")), *active_messages[1:]]
                                if len(active_messages) > 1 and active_messages[-1].role == "user":
                                    active_messages[-1] = Message(
                                        "user",
                                        active_messages[-1].content + "\nReply with command lines only.",
                                    )
                            continue
                        raise ProviderError(
                            f"OpenAI Responses ({self.model} @ {httpx.URL(self.base_url).host}): HTTP {response.status_code}{detail}"
                        )
                    emitted_tool_cmds = False
                    text_chunks: list[str] = []
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            if native_cua and not emitted_tool_cmds and text_chunks:
                                for cmd_line in finalize_text_as_commands("".join(text_chunks), width=fw, height=fh):
                                    self.timing.mark_token()
                                    yielded = True
                                    yield cmd_line + "\n"
                            self.timing.mark_done()
                            return
                        event = json.loads(data)
                        kind = event["type"]
                        if native_cua and kind == "response.output_item.done":
                            item = event.get("item") or {}
                            item_type = item.get("type")
                            out_lines: list[str] = []
                            if item_type == "computer_call":
                                out_lines = computer_call_item_to_lines(item, width=fw, height=fh)
                            elif item_type == "function_call":
                                out_lines = function_call_item_to_lines(item)
                            elif item_type == "message" and not text_chunks:
                                msg_txt = extract_message_text(item)
                                if msg_txt:
                                    text_chunks.append(msg_txt)
                            for cmd_line in out_lines:
                                self.timing.mark_token()
                                yielded = True
                                emitted_tool_cmds = True
                                yield cmd_line + "\n"
                        elif kind == "response.output_text.delta":
                            delta = event.get("delta") or ""
                            if native_cua:
                                text_chunks.append(delta)
                            else:
                                self.timing.mark_token()
                                yielded = True
                                yield delta
                        elif kind == "response.completed":
                            resp_obj = event.get("response") or {}
                            if native_cua and not emitted_tool_cmds:
                                # Safety net: inspect response.output if items weren't streamed via output_item.done.
                                fallback_lines: list[str] = []
                                for item in resp_obj.get("output") or []:
                                    if not isinstance(item, dict):
                                        continue
                                    it = item.get("type")
                                    if it == "computer_call":
                                        fallback_lines.extend(computer_call_item_to_lines(item, width=fw, height=fh))
                                    elif it == "function_call":
                                        fallback_lines.extend(function_call_item_to_lines(item))
                                    elif it == "message" and not text_chunks:
                                        msg_txt = extract_message_text(item)
                                        if msg_txt:
                                            text_chunks.append(msg_txt)
                                if fallback_lines:
                                    for cmd_line in fallback_lines:
                                        self.timing.mark_token()
                                        yielded = True
                                        emitted_tool_cmds = True
                                        yield cmd_line + "\n"
                                elif text_chunks:
                                    for cmd_line in finalize_text_as_commands("".join(text_chunks), width=fw, height=fh):
                                        self.timing.mark_token()
                                        yielded = True
                                        yield cmd_line + "\n"
                            self.timing.mark_done()
                            usage = resp_obj.get("usage") or {}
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
                if yielded or transport_retries > 0:
                    raise
                transport_retries += 1
                await _http.reset(self.base_url)
                self.timing = StreamTiming()


def create(model, config):
    return OpenAIResponses(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
        reasoning_effort=getattr(config, "reasoning_effort", "") or None,
    )

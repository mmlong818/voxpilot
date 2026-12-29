"""OpenAI Realtime / GPT-Live WebRTC SDP exchange & local tool-call bridge.

Architecture (Skydive Transceiver parity over OpenAI's official public WebRTC API):
- Main OpenAI API key stays strictly inside the local Python Brain (never sent to WebView JS).
- Frontend WebView2/Browser opens a native `RTCPeerConnection` (Opus mic + optional screen video
  track + `oai-events` DataChannel) and sends its SDP offer to the local Brain.
- Python Brain posts the SDP offer + session configuration (model, instructions, tools, VAD)
  to OpenAI `POST /v1/realtime/calls` (with automatic fallback to `POST /v1/realtime?model=...`)
  and returns the SDP answer to the frontend.
- Function calls arriving on `oai-events` are routed back to Python via `live.tool.call`,
  executing through the exact same `SafetyGate`, `Resolver`, and `WireSink` path!
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from ..config import Config
from ..providers import _http
from ..redact import redact
from .agent import LIVE_PROMPT, TOOLS

DEFAULT_WEBRTC_BASE = "https://api.openai.com/v1"


@dataclass
class WebRTCAnswer:
    sdp: str
    model: str
    call_id: str = ""
    fallback_reason: str = ""


_ZH_TRANSCRIBE_PROMPT = (
    "请使用简体中文准确转写电脑语音控制指令，保留英文软件名与阿拉伯数字，"
    "例如：打开计算器、关闭网易云音乐、打开网龙99U、点击播放按钮、上一首、向下滚动。"
)


def _build_session_config(
    *,
    model: str,
    instructions: str,
    silence_ms: int = 420,
    voice: str = "marin",
) -> dict[str, Any]:
    tools = [
        {
            "type": "function",
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        }
        for spec in TOOLS
    ]
    return {
        "type": "realtime",
        "model": model,
        "instructions": instructions,
        "tools": tools,
        "tool_choice": "auto",
        "audio": {
            "input": {
                "transcription": {
                    "model": "gpt-4o-mini-transcribe",
                    "language": "zh",
                    "prompt": _ZH_TRANSCRIBE_PROMPT,
                },
                "turn_detection": {
                    "type": "server_vad",
                    "silence_duration_ms": max(200, int(silence_ms)),
                    "prefix_padding_ms": 220,
                    "create_response": True,
                    "interrupt_response": True,
                },
            },
            "output": {"voice": voice},
        },
    }


def _strip_vendor_prefix(spec: str) -> str:
    raw = str(spec or "").strip()
    if ":" in raw:
        return raw.split(":", 1)[1].strip()
    return raw


async def exchange_webrtc_sdp(
    *,
    sdp_offer: str,
    cfg: Config,
    model_spec: str | None = None,
    instructions: str = LIVE_PROMPT,
    silence_ms: int = 420,
) -> WebRTCAnswer:
    """Exchange a browser WebRTC SDP offer with OpenAI Realtime / GPT-Live and return the SDP answer."""
    offer = str(sdp_offer or "").strip()
    if not offer or "v=0" not in offer:
        raise ValueError("invalid WebRTC SDP offer")
    api_key = cfg.api_key("openai")
    if not api_key:
        raise ValueError("未配置 OpenAI 官方 API Key，无法建立 WebRTC 实时音视频连接")

    base = (cfg.base_url("openai") or DEFAULT_WEBRTC_BASE).rstrip("/")
    chosen_model = _strip_vendor_prefix(model_spec or "") or "gpt-realtime-2.1"
    client = _http.client(base)
    headers = {"Authorization": f"Bearer {api_key}"}

    async def _post_calls(target_model: str) -> tuple[int, str, str]:
        session_obj = _build_session_config(
            model=target_model,
            instructions=instructions,
            silence_ms=silence_ms,
        )
        # Official GA endpoint: multipart/form-data with `sdp` + `session` JSON.
        resp = await client.post(
            f"{base}/realtime/calls",
            headers=headers,
            files={
                "sdp": (None, offer, "application/sdp"),
                "session": (None, json.dumps(session_obj, ensure_ascii=False), "application/json"),
            },
            timeout=15.0,
        )
        call_id = resp.headers.get("location", "").rstrip("/").rsplit("/", 1)[-1]
        if resp.status_code in (404, 405):
            # Compatibility fallback for older Realtime SDP endpoint.
            resp = await client.post(
                f"{base}/realtime",
                params={"model": target_model},
                headers={**headers, "Content-Type": "application/sdp"},
                content=offer.encode("utf-8"),
                timeout=15.0,
            )
            call_id = resp.headers.get("location", "").rstrip("/").rsplit("/", 1)[-1]
        return resp.status_code, resp.text, call_id

    status, body, call_id = await _post_calls(chosen_model)
    fallback_reason = ""

    # Graceful model fallback: if gpt-live-1.2 is not enabled on the user's tier yet,
    # transparently negotiate gpt-realtime-2.1 over WebRTC instead of failing.
    if status >= 400 and chosen_model == "gpt-live-1.2":
        fb_model = "gpt-realtime-2.1"
        fb_status, fb_body, fb_call_id = await _post_calls(fb_model)
        if fb_status < 400 and "v=0" in fb_body:
            return WebRTCAnswer(
                sdp=fb_body,
                model=fb_model,
                call_id=fb_call_id,
                fallback_reason="当前账号暂未开通 GPT-Live-1.2，已自动切换为 GPT-Realtime-2.1 WebRTC 通道。",
            )
        status, body = fb_status, fb_body

    if status >= 400 or "v=0" not in body:
        detail = redact(body.strip()[:220]) or f"HTTP {status}"
        raise RuntimeError(f"OpenAI WebRTC 握手失败（{status}）：{detail}")

    return WebRTCAnswer(sdp=body, model=chosen_model, call_id=call_id, fallback_reason=fallback_reason)

"""Offline regression tests for VoxPilot v0.3.25:
1. STT silence trimming, Whisper/transcribe hallucination scrubbing, and AdaptiveVAD click rejection.
2. ProviderGrounder max_tokens=512 (no response.incomplete) & fast AX->grounder fallback for webpage clicks.
3. AppCatalog App-List-First matching across ALL installed apps (not just 5 categories).
4. OpenAI Realtime server_vad noise threshold & silence duration tuning.
"""
from __future__ import annotations

import array
import asyncio
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from freefall.app_catalog import AppCatalog, AppEntry
from freefall.audio.stt import clean_transcript, trim_silence_pcm16
from freefall.live.agent import AdaptiveVAD
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.live.resolve import ProviderGrounder, Resolver
from freefall.types import DisplayGeometry, Frame


def _pcm_tone(seconds: float, amp: int, rate: int = 24000) -> bytes:
    n = int(seconds * rate)
    arr = array.array("h", [amp if (i // 20) % 2 == 0 else -amp for i in range(n)])
    return arr.tobytes()


def _make_frame() -> Frame:
    buf = BytesIO()
    Image.new("RGB", (1600, 900), (255, 255, 255)).save(buf, format="JPEG")
    return Frame(
        seq=1,
        t=1.0,
        jpeg=buf.getvalue(),
        width=1600,
        height=900,
        display=DisplayGeometry(display_id=1, x=0, y=0, width_pt=1600, height_pt=900, scale=1.0),
    )


def test_clean_transcript_removes_whisper_hallucinations_and_preserves_commands():
    assert clean_transcript("谢谢观看") == ""
    assert clean_transcript("感谢收看。") == ""
    assert clean_transcript("字幕由Amara.org社区提供") == ""
    assert clean_transcript("Thank you for watching.") == ""
    assert clean_transcript("打开微信。谢谢观看") == "打开微信"
    assert clean_transcript("在网站内向下翻，请订阅点赞") == "在网站内向下翻"
    assert clean_transcript("打开 bilibili.com") == "打开 bilibili.com"


def test_trim_silence_pcm16_drops_silence_and_clicks_but_keeps_speech():
    silence = _pcm_tone(0.8, 0)
    assert trim_silence_pcm16(silence, 24000) == b""

    # Single 40ms mouse click surrounded by silence -> rejected (< 120ms voiced).
    click = _pcm_tone(0.3, 0) + _pcm_tone(0.04, 6000) + _pcm_tone(0.3, 0)
    assert trim_silence_pcm16(click, 24000) == b""

    # Real 300ms speech surrounded by long silence -> trimmed tightly, non-empty.
    speech = _pcm_tone(1.0, 0) + _pcm_tone(0.3, 5000) + _pcm_tone(1.0, 0)
    trimmed = trim_silence_pcm16(speech, 24000)
    assert 0 < len(trimmed) < len(speech)


def test_adaptive_vad_passes_quiet_and_clear_speech_and_keeps_long_hangover():
    vad = AdaptiveVAD()
    quiet_bg = _pcm_tone(0.08, 80)
    normal_speech = _pcm_tone(0.08, 900)  # ~0.027 RMS normal laptop mic speech
    clear_speech = _pcm_tone(0.08, 5000)

    # Quiet background stays closed.
    assert vad.process(quiet_bg, 1.0) == (False, False)
    # Normal laptop mic speech triggers immediately with zero dropped syllables.
    assert vad.process(normal_speech, 2.0) == (True, True)
    # Trailing silence stays open for >= 1.0s so OpenAI server_vad always detects speech_stopped!
    assert vad.process(quiet_bg, 2.8) == (True, False)
    assert vad.process(quiet_bg, 3.5) == (False, False)
    # Clear speech also triggers immediately.
    vad2 = AdaptiveVAD()
    assert vad2.process(clear_speech, 4.0) == (True, True)


def test_provider_grounder_uses_512_max_tokens_and_locates_webpage_click():
    seen_max_tokens: list[int] = []

    class FakeProvider:
        name = "openai:gpt-6.1-terra"
        timing = None

        async def stream(self, msgs, *, images=(), max_tokens=800):
            seen_max_tokens.append(max_tokens)
            yield "click 812 430"

    g = ProviderGrounder.__new__(ProviderGrounder)
    g.spec = "openai:gpt-6.1-terra"
    g.provider = FakeProvider()
    g.name = g.spec
    g.calls = 0
    g.input_tokens = 0
    g.output_tokens = 0

    pt = asyncio.run(g.locate("第一个视频", _make_frame()))
    assert pt == (812, 430)
    assert seen_max_tokens == [512]


def test_resolver_falls_back_quickly_to_grounder_for_webpage_links():
    ax_calls = 0

    async def ax_only_toolbar():
        nonlocal ax_calls
        ax_calls += 1
        return [{"n": 1, "role": "AXEdit", "title": "地址和搜索栏", "x": 200, "y": 40, "w": 700, "h": 36}]

    class FakeGrounder:
        name = "openai:gpt-6.1-terra"

        async def locate(self, target: str, _frame: Frame):
            return (620, 410)

    r = Resolver(ax_query=ax_only_toolbar, grounder=FakeGrounder(), frame=_make_frame)
    found = asyncio.run(r.find("播放按钮"))
    assert found is not None
    assert (found.x, found.y) == (620, 410)
    assert ax_calls <= 2


def test_app_catalog_matches_any_installed_app_over_web_search(tmp_path):
    entries = [
        AppEntry("Microsoft Edge", "msedge.exe", "exe", ("Edge", "msedge")),
        AppEntry("微信", r"C:\WeChat\WeChat.exe", "exe", ("WeChat", "微信")),
        AppEntry("剪映专业版", r"C:\Jianying\JianyingPro.exe", "lnk", ("剪映", "CapCut")),
    ]
    cat = AppCatalog(tmp_path / "catalog.json", entries=entries)
    hint = cat.request_resolution_hint("帮我打开剪映剪个视频")
    assert hint is not None
    assert "APP-LIST-FIRST MATCH" in hint
    assert "剪映专业版" in hint
    assert "DO NOT search for it in a web browser" in hint


def test_openai_realtime_vad_never_deadlocks_with_adaptive_vad_hangover():
    from freefall.live import TOOLS

    backend = OpenAIRealtimeBackend(api_key="sk-test")
    s = backend.session_update("sys", TOOLS)["session"]
    vad = s["audio"]["input"]["turn_detection"]
    assert 0.45 <= vad["threshold"] <= 0.58
    # Critical invariant: AdaptiveVAD hangover MUST exceed server_vad silence_duration_ms
    # by at least 500ms so OpenAI always sees enough trailing silence to fire speech_stopped!
    assert AdaptiveVAD().hangover_s * 1000 >= vad["silence_duration_ms"] + 500

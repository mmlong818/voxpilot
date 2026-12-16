"""Offline heuristic decider. No network, instant, deliberately conservative.

Used as the fallback when no decider key is configured and inside the safety
gate when a remote decider times out.
"""
from __future__ import annotations

import re
import time
from typing import Sequence

from ..types import Frame
from .base import Answer, Question

# Irreversible, high-risk actions only: sending, deleting, paying, credentials.
RISKY = re.compile(
    r"\b(send|sent|reply|forward|publish|post|tweet|submit|delete|remove|erase|trash|empty\s+trash|"
    r"permanently|uninstall|format|rm\s+-rf|drop\s+table|buy|purchase|pay|payment|checkout|"
    r"place\s+order|order\s+now|transfer|wire|password|passcode|credentials?)\b"
    r"|(?:删除|永久删除|清空|卸载|格式化|发送|提交|发布|付款|支付|结账|转账|下单|确认购买|密码|验证码)",
    re.I,
)
BACKS_OUT = re.compile(r"\b(cancel|close|back|dismiss|keep|no|never\s*mind)\b|(?:取消|关闭|返回|放弃)", re.I)
MILD = re.compile(r"\b(save|download|install|accept|allow|share|invite|reply|forward|close|quit)\b", re.I)
IMPERATIVE = re.compile(
    r"\b(open|search|click|go to|find|show|type|scroll|close|play|send|write|move|start|stop|"
    r"can you|could you|please|help me|let'?s|freefall|voxpilot)\b"
    r"|(?:打开|搜索|点击|帮我|请|滚动|输入|切换|停止|关闭)",
    re.I,
)


def _risk_norm(text: str) -> str:
    return re.sub(r"[_-]+", " ", text) if text else ""


def risky(text: str) -> bool:
    """True when `text` names an irreversible action and is not a Cancel/Back control."""
    norm = _risk_norm(text)
    return bool(norm and RISKY.search(norm) and not BACKS_OUT.search(norm))


def risk_level(text: str, levels: int = 5) -> float:
    """0 .. levels-1."""
    norm = _risk_norm(text)
    top = levels - 1
    if RISKY.search(norm):
        return float(top)
    if MILD.search(norm):
        return float(max(1, top // 2))
    return 0.0


class LocalDecider:
    name = "local"

    async def decide(
        self, questions: list[Question], *, text: str = "", images: Sequence[Frame] = (), state: dict | None = None
    ) -> list[Answer]:
        start = time.perf_counter()
        out = []
        for q in questions:
            a = Answer(q.name, q.kind, backend=self.name)
            if q.kind == "predicate":
                if q.name == "addressed_to_agent":
                    a.probability = 0.85 if IMPERATIVE.search(text) else 0.3
                elif q.name == "needs_replan":
                    a.probability = 0.1
                else:
                    a.probability = 0.5
            elif q.kind == "choice":
                opts = q.options or []
                words = set(re.findall(r"\w+", text.lower()))
                scores = [len(words & set(re.findall(r"\w+", o.lower()))) + 0.01 for o in opts]
                total = sum(scores) or 1.0
                a.probabilities = {o: s / total for o, s in zip(opts, scores)}
                a.choice = max(a.probabilities, key=a.probabilities.get) if opts else None
            else:
                a.score = risk_level(text, q.levels or 5)
            a.latency_ms = (time.perf_counter() - start) * 1000
            out.append(a)
        return out


def create(spec_rest: str, config) -> LocalDecider:
    return LocalDecider()

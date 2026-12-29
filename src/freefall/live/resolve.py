"""Resolve a spoken target ("the search field", "the second result") to a point.

Order, cheapest first:
1. the accessibility tree from the client (zero model cost, a few ms);
2. a grounding model on the newest frame (configurable: Gemini computer use,
   any vision model through a provider spec, or a local MLX/LM Studio server
   through `openai-compatible:` / `lmstudio:`).

The live model never sends raw coordinates it is unsure of: it names the
target and this module finds it.
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..commands import POINTER, Command, parse_line
from ..providers.base import Message
from ..types import Frame

TEXT_ROLES = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXEdit"}
BUTTON_ROLES = {
    "AXButton", "AXMenuButton", "AXPopUpButton", "AXLink", "AXHyperlink",
    "AXCheckBox", "AXRadioButton", "AXTab", "AXTabItem", "AXMenuItem", "AXSplitButton",
}
ROLE_WORDS: dict[str, set[str]] = {
    "field": TEXT_ROLES,
    "box": TEXT_ROLES,
    "input": TEXT_ROLES,
    "textbox": TEXT_ROLES,
    "searchbox": TEXT_ROLES,
    "bar": TEXT_ROLES,
    "address": TEXT_ROLES,
    "输入框": TEXT_ROLES,
    "搜索框": TEXT_ROLES,
    "地址栏": TEXT_ROLES,
    "文本框": TEXT_ROLES,
    "button": BUTTON_ROLES,
    "按钮": BUTTON_ROLES,
    "link": {"AXLink", "AXHyperlink"},
    "链接": {"AXLink", "AXHyperlink"},
    "checkbox": {"AXCheckBox"},
    "tab": {"AXTab", "AXTabItem", "AXRadioButton"},
    "标签": {"AXTab", "AXTabItem"},
    "标签页": {"AXTab", "AXTabItem"},
    "menu": {"AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXMenuBarItem"},
    "菜单": {"AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXMenuBarItem"},
}
ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "last": -1,
}
STOP = {"the", "a", "an", "on", "in", "of", "to", "at", "for", "please", "that", "this", "it", "one", "item", "element", "named", "called", "labeled", "with", "list", "page", "screen", "window", "click", "open", "press", "tap"}
INTERACTIVE = TEXT_ROLES | BUTTON_ROLES | {"AXCell", "AXRow", "AXMenuBarItem", "AXDisclosureTriangle", "AXImage", "AXStaticText", "AXListItem", "AXTreeItem"}


def words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.lower()):
        if w.isascii():
            out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
        else:
            out.append(w)
            # Also add 2-char CJK bigrams so "地址栏" matches Windows Edge's "地址和搜索栏".
            if len(w) > 2:
                for i in range(len(w) - 1):
                    out.append(w[i : i + 2])
    return out


@dataclass
class Found:
    x: int
    y: int
    label: str
    via: str  # "ax" | "grounder:<name>"
    ms: float
    score: float = 1.0
    role: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "label": self.label, "via": self.via, "ms": round(self.ms, 1)}


def candidate_text(c: dict) -> str:
    return " ".join(str(c.get(k) or "") for k in ("title", "label", "placeholder", "id", "value"))


def describe(c: dict) -> str:
    name = next((c[k] for k in ("title", "label", "placeholder", "id") if c.get(k)), "")
    return f"{c.get('role', '')} '{name}'".strip()


CONTAINER_ROLES = {"AXDocument", "AXPane", "AXWindow", "AXGroup", "AXApplication", "AXWebArea"}
_POS_TOP = ("上面", "上方", "顶部", "最上", "top", "upper")
_POS_BOTTOM = ("下面", "下方", "底部", "最下", "bottom", "lower")
_POS_LEFT = ("左侧", "左边", "最左", "left")
_POS_RIGHT = ("右侧", "右边", "最右", "right")
_POS_TOKENS = {"上面", "上方", "顶部", "下面", "下方", "底部", "左侧", "左边", "右侧", "右边", "右上角", "左上角", "右下角", "左下角"}


def _positional_bias(target: str, c: dict) -> float:
    low = target.lower()
    y = float(c.get("y", 0) or 0)
    x = float(c.get("x", 0) or 0)
    bias = 0.0
    if any(k in low for k in _POS_TOP) or "右上" in low or "左上" in low:
        bias += -y * 1e-4
    elif any(k in low for k in _POS_BOTTOM) or "右下" in low or "左下" in low:
        bias += y * 1e-4
    if any(k in low for k in _POS_LEFT) or "左上" in low or "左下" in low:
        bias += -x * 1e-4
    elif any(k in low for k in _POS_RIGHT) or "右上" in low or "右下" in low:
        bias += x * 1e-4
    return bias


def score_candidate(target_words: list[str], roles: set[str] | None, c: dict) -> float:
    role = c.get("role", "")
    if role in CONTAINER_ROLES and (not roles or role not in roles):
        return 0.0
    if c.get("w", 1) <= 0 or c.get("h", 1) <= 0:
        return 0.0
    cw = set(words(candidate_text(c)))
    if not target_words:
        # Never blindly pick an arbitrary button/input when there are no content words.
        return 0.0
    hit = sum(
        1
        for w in target_words
        if w in cw or any(x.startswith(w) or w.startswith(x) for x in cw if len(x) >= 2)
    )
    if hit == 0:
        return 0.0
    s = hit / len(target_words)
    if roles:
        s = s + 0.3 if role in roles else s * 0.5
    if role == "AXStaticText":
        s *= 0.8
    elif role not in INTERACTIVE:
        s *= 0.6
    return min(s, 1.0)


def match_ax(target: str, candidates: list[dict], threshold: float = 0.5) -> tuple[dict, float] | None:
    """Best AX candidate for a description, with ordinals ("second result") and spatial hints."""
    toks = words(target)
    ordinal = next((ORDINALS[t] for t in toks if t in ORDINALS), None)
    roles: set[str] | None = None
    for t in toks:
        if t in ROLE_WORDS:
            roles = (roles or set()) | ROLE_WORDS[t]
    for rw, rset in ROLE_WORDS.items():
        if not rw.isascii() and rw in target:
            roles = (roles or set()) | rset
    # Drop positional modifiers and role suffix words so e.g. "上方地址栏" focuses on "地址"
    # and "刷新按钮" focuses on "刷新" instead of diluting scores with bigrams like "新按".
    cleaned_target = target
    for pt in _POS_TOKENS:
        cleaned_target = cleaned_target.replace(pt, " ")
    for rw in ROLE_WORDS:
        if not rw.isascii() and len(rw) >= 2 and rw in cleaned_target and rw not in {"地址栏", "搜索框", "输入框", "文本框"}:
            cleaned_target = cleaned_target.replace(rw, " ")
    content_toks = words(cleaned_target) if cleaned_target.strip() else toks
    content = [t for t in content_toks if t not in STOP and t not in ORDINALS and t not in ROLE_WORDS and t not in _POS_TOKENS]
    if not content:
        content = [t for t in toks if t not in STOP and t not in ORDINALS and t not in ROLE_WORDS and t not in _POS_TOKENS]
    scored = [(score_candidate(content, roles, c), c) for c in candidates]
    scored = [(s, c) for s, c in scored if s > 0]
    if not scored:
        return None
    best = max(s for s, _ in scored)
    if best < threshold:
        return None
    if ordinal is None:
        s, c = max(scored, key=lambda sc: (round(sc[0], 4), _positional_bias(target, sc[1]), -sc[1].get("y", 0)))
        return c, s
    # Ordinals: among good matches, keep the most common role (rows of
    # results rather than the heading that also says "results"), then count
    # in reading order.
    group = [(s, c) for s, c in scored if s >= best - 0.15]
    counts: dict[str, int] = {}
    for _, c in group:
        counts[c.get("role", "")] = counts.get(c.get("role", ""), 0) + 1
    role = max(counts, key=lambda r: (counts[r], r in INTERACTIVE and r != "AXStaticText"))
    group = sorted((c for _, c in group if c.get("role", "") == role), key=lambda c: (round(c.get("y", 0) / 8), c.get("x", 0)))
    if not group:
        return None
    i = len(group) - 1 if ordinal == -1 else ordinal - 1
    if i >= len(group):
        return None
    return group[i], best


_BLANK_AREA_PHRASES: tuple[str, ...] = (
    "空白处", "空白区", "空白区域", "空白地方", "空白位置",
    "桌面空白", "空白桌面", "桌面背景", "桌面空地", "壁纸",
    "empty space", "empty area", "empty desktop", "empty spot",
    "blank space", "blank area", "blank desktop", "blank spot",
    "desktop background", "wallpaper",
)
_BLANK_AREA_EXCLUSIONS: tuple[str, ...] = (
    "文档", "表格", "演示", "文件", "按钮", "图标", "标签", "模板", "页面",
    "button", "icon", "document", "template", "file", "tab", "input", "field",
)
_BLANK_AREA_STRONG: tuple[str, ...] = (
    "桌面空白", "空白桌面", "桌面背景", "桌面空地", "壁纸",
    "empty desktop", "blank desktop", "desktop background", "wallpaper",
)


def is_blank_area_target(target: str) -> bool:
    """True when the target refers to an empty/blank desktop or pane area rather than a UI control."""
    low = (target or "").strip().lower()
    if not low:
        return False
    if any(p in low for p in _BLANK_AREA_STRONG):
        return True
    if any(ex in low for ex in _BLANK_AREA_EXCLUSIONS):
        return False
    return any(p in low for p in _BLANK_AREA_PHRASES)


def _blank_area_fallback_point(frame: Frame) -> tuple[int, int]:
    """Safe default empty-area point (right-middle desktop, avoiding icons, top dock, and taskbar)."""
    w = max(1, int(frame.width))
    h = max(1, int(frame.height))
    fx = int(w * 0.62)
    fy = int(h * 0.45)
    if w >= 160:
        fx = max(48, min(w - 48, fx))
    else:
        fx = max(0, min(w - 1, fx))
    if h >= 260:
        fy = max(96, min(h - 84, fy))
    else:
        fy = max(0, min(h - 1, fy))
    return fx, fy


class ProviderGrounder:
    """Ask a vision model for one `click X Y` line on the newest frame.

    Works with `gemini-computer-use:<model>` (native computer-use actions on
    a 0-999 grid, mapped back to frame pixels by the adapter), any provider
    that takes images, and local servers (MLX via `mlx_vlm.server` or LM
    Studio) through `openai-compatible:` / `lmstudio:` specs.
    """

    def __init__(self, spec: str, config):
        from ..providers import get_provider

        self.spec = spec
        self.provider = get_provider(spec, config)
        self.name = spec
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    async def locate(self, target: str, frame: Frame) -> tuple[int, int] | None:
        from ..commands import GRID, NORM1000, coordinate_space, grid_to_frame

        grid = coordinate_space(self.provider) == NORM1000  # e.g. Gemini models point on a 0-1000 grid
        if grid:
            units = f"on a 0-{GRID} grid (0 0 top-left, {GRID} {GRID} bottom-right)"
        else:
            units = (
                f"in exact integer screenshot pixels for this {frame.width}x{frame.height} image "
                f"(0 <= X < {frame.width}, 0 <= Y < {frame.height}; origin 0 0 top-left, "
                f"bottom-right {frame.width - 1} {frame.height - 1}; DO NOT normalize to 0-1000)"
            )
        if is_blank_area_target(target):
            sys_prompt = (
                "You are a precision GUI visual grounding model. Inspect the attached screenshot carefully "
                "and output ONLY one exact `click X Y` command line targeting a clear, unobstructed blank/empty area "
                "(away from desktop icons, open windows, top floating dock, and bottom taskbar)."
            )
            prompt = (
                f"Locate an unobstructed blank/empty pixel for: {target}.\n"
                "Avoid desktop icons, open app windows, the top 90px dock area, and the bottom 72px taskbar.\n"
                f"Reply with ONLY one line `click X Y` {units}, or `say \"not found\"` if no empty area is visible."
            )
        else:
            sys_prompt = (
                "You are a precision GUI visual grounding model. Inspect the attached screenshot carefully "
                "and output ONLY one exact `click X Y` command line targeting the center of the requested control."
            )
            prompt = (
                f"Locate the exact visual center of: {target}.\n"
                f"Reply with ONLY one line `click X Y` {units}, or `say \"not found\"` if it is not clearly visible."
            )
        msgs = [
            Message("system", sys_prompt),
            Message("user", prompt),
        ]
        text = ""
        self.calls += 1
        # Allow enough output tokens for low-effort visual reasoning before emitting `click X Y`.
        async for chunk in self.provider.stream(msgs, images=[frame], max_tokens=512):
            text += chunk
        t = getattr(self.provider, "timing", None)
        self.input_tokens += getattr(t, "input_tokens", 0) or 0
        self.output_tokens += getattr(t, "output_tokens", 0) or 0
        for line in text.splitlines():
            if grid:
                p = parse_line(line, width=GRID + 1, height=GRID + 1)
                p = grid_to_frame(p, frame.width, frame.height) if isinstance(p, Command) else p
            else:
                p = parse_line(line, width=frame.width, height=frame.height)
            if isinstance(p, Command) and p.verb in POINTER and "x" in p.args:
                return int(p.args["x"]), int(p.args["y"])
        return None


AxQuery = Callable[[], Awaitable[list[dict] | None]]


class Resolver:
    """Tiers: AX fuzzy match (free, ms) -> a choice question over the numbered
    AX table (Decisions API, text only) -> pixel grounder on the frame."""

    def __init__(
        self,
        ax_query: AxQuery | None,
        grounder: ProviderGrounder | None,
        frame: Callable[[], Frame | None],
        chooser=None,
        max_choices: int = 40,
    ):
        self.ax_query = ax_query
        self.grounder = grounder
        self.frame = frame
        # Never use the offline regex `LocalDecider` stub as an AX choice picker:
        # without an LLM it ties every option equally and blindly clicks options[0]
        # (often a full-window Electron Document/Pane center) instead of calling the grounder!
        self.chooser = None if getattr(chooser, "name", "") == "local" else chooser
        self.max_choices = max_choices
        self.stats = {"ax": 0, "ax_choice": 0, "grounder": 0, "miss": 0}

    def _found(self, c: dict, via: str, t0: float, score: float) -> Found:
        return Found(
            int(c["x"] + c["w"] / 2), int(c["y"] + c["h"] / 2), describe(c), via,
            (time.perf_counter() - t0) * 1000, score, c.get("role", ""),
        )

    async def _choose(self, target: str, cands: list[dict]) -> dict | None:
        from ..decide.base import Question

        if self.chooser is None or getattr(self.chooser, "name", "") == "local":
            return None
        usable = [
            c
            for c in cands
            if c.get("w", 0) > 0 and c.get("h", 0) > 0 and c.get("role", "") not in CONTAINER_ROLES
        ][: self.max_choices]
        if not usable:
            return None
        # Reading order, numbered, so "second" and "below X" are answerable.
        usable.sort(key=lambda c: (round(c.get("y", 0) / 8), c.get("x", 0)))
        options = [f"{i + 1}. {describe(c)}" + (f" = {c['value'][:40]!r}" if c.get("value") else "") for i, c in enumerate(usable)]
        options.append("none of these")
        q = Question(
            name="target",
            kind="choice",
            instructions=f"Elements of the app on screen, in reading order (top to bottom). Which one does the user mean by: {target!r}?",
            options=options,
        )
        try:
            answers = await asyncio.wait_for(self.chooser.decide([q], text=target), 6)
        except Exception:
            return None
        a = answers[0] if answers else None
        if a is None or not a.choice or a.choice == "none of these":
            return None
        p = (a.probabilities or {}).get(a.choice, a.confidence if a.confidence is not None else 1.0)
        if p is not None and p < 0.4:
            return None
        return usable[options.index(a.choice)] if a.choice in options else None

    async def find(self, target: str, *, wait_s: float = 1.5) -> Found | None:
        """AX first (retrying briefly: the element may be about to appear),
        then the grounder. Blank-area targets skip AX and go straight to vision grounding."""
        t0 = time.perf_counter()
        deadline = t0 + wait_s
        cands: list[dict] | None = None
        ax_tries = 0
        blank_area = is_blank_area_target(target)
        while not blank_area and self.ax_query is not None:
            ax_tries += 1
            try:
                cands = await self.ax_query()
            except Exception:
                # Never let an OS accessibility/COM glitch block visual grounding fallback.
                cands = None
                break
            if cands is None:  # client cannot answer AX queries
                break
            m = match_ax(target, cands)
            if m:
                c, s = m
                self.stats["ax"] += 1
                return self._found(c, "ax", t0, s)
            # When we already have a visual grounder and AX returned elements that didn't
            # match (common for webpage links/videos inside Chromium), retry at most once
            # instead of stalling 1.5s before falling back to vision grounding.
            if self.grounder is not None and cands and ax_tries >= 2:
                break
            if time.perf_counter() >= deadline:
                break
            await asyncio.sleep(0.2)
        if not blank_area and cands and self.chooser is not None:
            c = await self._choose(target, cands)
            if c is not None:
                self.stats["ax_choice"] += 1
                return self._found(c, "ax+choice", t0, 0.8)
        frame = self.frame()
        if self.grounder is not None and frame is not None:
            try:
                pt = await asyncio.wait_for(self.grounder.locate(target, frame), 15)
            except Exception:
                pt = None
            if pt:
                self.stats["grounder"] += 1
                return Found(pt[0], pt[1], target, f"grounder:{self.grounder.name}", (time.perf_counter() - t0) * 1000, 0.7)
        if blank_area and frame is not None:
            fx, fy = _blank_area_fallback_point(frame)
            self.stats["grounder"] += 1
            return Found(fx, fy, target, "blank-fallback", (time.perf_counter() - t0) * 1000, 0.6)
        self.stats["miss"] += 1
        return None

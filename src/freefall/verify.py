"""Post-action visual verification and single-click vs. double-click intelligence.

Provides lightweight, deterministic (<3 ms) visual outcome verification shared across:
  - Live Voice WS (`LiveAgent.tool_act`)
  - Live Voice WebRTC (`Session.handle_live_tool_call`)
  - Multi-step desktop planner (`Brain._settle`)

Distinguishes between:
  * `verified_changed` — meaningful visual change outside the clicked row or foreground window switch.
  * `selected_only`    — single click only highlighted/selected the target row/icon without activating it
                         (e.g., clicking a song row in NetEase Cloud Music / QQ Music / Spotify,
                         or clicking a Desktop / File Explorer icon).
  * `no_change`        — no measurable screen or foreground window change after execution.
  * `unverified`       — before/after frame was unavailable (e.g., dry-run or synthetic mock frame).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from io import BytesIO
from typing import Literal

from PIL import Image, ImageChops

from .types import Frame

ClickExpectation = Literal["single", "double", "verify"]
VerifyOutcome = Literal["verified_changed", "selected_only", "no_change", "unverified"]

# Apps where list rows / song items / icons normally require DOUBLE-CLICK to play or open
# (whereas explicit play/toolbar buttons still take a single click).
_DOUBLE_CLICK_APPS = (
    "cloudmusic",
    "netease",
    "网易云",
    "qqmusic",
    "qq音乐",
    "kugou",
    "酷狗",
    "kuwo",
    "酷我",
    "spotify",
    "apple music",
    "itunes",
    "foobar",
    "musicbee",
    "potplayer",
    "vlc",
    "explorer",
    "文件资源管理器",
    "program manager",
    "desktop",
    "桌面",
)

# Explicit single-click control keywords (buttons, toggles, links, menus, inputs).
# Never suggest auto-upgrading these into a double-click (avoid play->pause or double-submit!).
_EXPLICIT_SINGLE_TOKENS = (
    "播放按钮",
    "播放键",
    "播放全部",
    "暂停",
    "上一首",
    "下一首",
    "切歌",
    "按钮",
    "按键",
    "开关",
    "勾选",
    "复选框",
    "单选",
    "标签",
    "菜单",
    "关闭",
    "最小化",
    "最大化",
    "下载",
    "确认",
    "确定",
    "取消",
    "发送",
    "提交",
    "付款",
    "支付",
    "购买",
    "删除",
    "搜索",
    "输入框",
    "地址栏",
    "链接",
    "play button",
    "play all",
    "pause",
    "next track",
    "previous track",
    "button",
    "btn",
    "toggle",
    "switch",
    "checkbox",
    "menu",
    "tab",
    "link",
    "submit",
    "send",
    "delete",
    "confirm",
    "download",
    "close",
    "search",
    "input",
    "▶",
    "⏸",
)

# Targets that represent list rows, songs, files, folders, or desktop icons (typically double-click).
_DOUBLE_CLICK_TARGET_TOKENS = (
    "歌曲",
    "这首",
    "第一首",
    "第二首",
    "第三首",
    "歌单里",
    "曲目",
    "音轨",
    "列表项",
    "这一行",
    "第一行",
    "第二行",
    "桌面图标",
    "快捷方式",
    "文件夹",
    "文本文档",
    ".txt",
    ".pdf",
    ".docx",
    ".xlsx",
    ".mp3",
    ".mp4",
    ".exe",
    "song row",
    "track row",
    "list item",
    "desktop icon",
    "shortcut",
    "folder",
    "file icon",
)

# High-risk / irreversible intent tokens that must NEVER be auto-suggested for double-click retry.
_NEVER_DOUBLE_TOKENS = (
    "发送",
    "付款",
    "支付",
    "购买",
    "下单",
    "转账",
    "删除",
    "清空",
    "卸载",
    "提交",
    "send",
    "pay",
    "purchase",
    "delete",
    "remove",
    "submit",
    "uninstall",
)


@dataclass
class ActionVerification:
    outcome: VerifyOutcome
    screen_changed: bool
    fg_changed: bool
    global_diff: float
    local_diff: float
    outer_diff: float
    click_expectation: ClickExpectation
    suggest_double_click: bool
    hint: str

    def to_dict(self) -> dict:
        return asdict(self)


def is_double_click_app(app_name: str) -> bool:
    low = (app_name or "").strip().lower()
    if not low:
        return False
    return any(tok in low for tok in _DOUBLE_CLICK_APPS)


def classify_click_expectation(
    target_desc: str = "",
    *,
    app_name: str = "",
    user_intent: str = "",
) -> ClickExpectation:
    """Classify whether a target is typically single-click, double-click, or needs visual verification."""
    t_low = (target_desc or "").strip().lower()
    u_low = (user_intent or "").strip().lower()
    combined = f"{t_low} {u_low}".strip()

    if any(tok in combined for tok in _NEVER_DOUBLE_TOKENS):
        return "single"
    # Explicit UI buttons/links/menus are always single-click even inside music players or Explorer.
    if t_low and any(tok in t_low for tok in _EXPLICIT_SINGLE_TOKENS):
        return "single"
    if not t_low and any(tok in u_low for tok in _EXPLICIT_SINGLE_TOKENS):
        return "single"

    # Explicit list rows, songs, files, folders, or desktop icons -> double-click.
    if any(tok in combined for tok in _DOUBLE_CLICK_TARGET_TOKENS):
        return "double"

    # Inside music players or Explorer/Desktop, a non-button play/open target is very likely a list row/icon.
    if is_double_click_app(app_name):
        if any(w in u_low for w in ("播放", "放这首", "听这首", "play ", "打开", "open ", "运行")):
            return "double"
        return "verify"

    return "verify"


def _decode_gray(frame: Frame | None, size: tuple[int, int] = (160, 90)) -> Image.Image | None:
    if frame is None or not frame.jpeg:
        return None
    try:
        img = Image.open(BytesIO(frame.jpeg)).convert("L")
        return img.resize(size)
    except Exception:
        return None


def _fg_signature(frame: Frame | None) -> tuple[str, str] | None:
    if frame is None or not isinstance(frame.meta, dict):
        return None
    fg = frame.meta.get("fg_window")
    if not isinstance(fg, dict):
        return None
    app = str(fg.get("app") or "").strip().lower()
    title = str(fg.get("title") or "").strip().lower()
    if not app and not title:
        return None
    return (app, title)


def compute_region_diffs(
    before: Frame | None,
    after: Frame | None,
    click_xy: tuple[int, int] | None = None,
    *,
    pixel_threshold: int = 22,
) -> tuple[float, float, float] | None:
    """Return `(global_diff, local_diff, outer_diff)` in `0.0..1.0`, or `None` if frames can't be decoded.

    When `click_xy` is supplied, the "local row band" covers a horizontal list-row strip around the
    clicked coordinate (`±22%` width, `±6%` height) so row-selection highlight changes in apps like
    NetEase Cloud Music or File Explorer are separated cleanly from real app state changes outside
    the clicked row (e.g., bottom playback controls changing or a new window/page opening).
    """
    if before is None or after is None:
        return None
    w, h = 160, 90
    im_a = _decode_gray(before, (w, h))
    im_b = _decode_gray(after, (w, h))
    if im_a is None or im_b is None:
        return None

    diff = ImageChops.difference(im_a, im_b)
    raw = diff.tobytes()
    total = len(raw)
    if total == 0:
        return 0.0, 0.0, 0.0

    if click_xy is None or before.width <= 0 or before.height <= 0:
        changed = sum(1 for v in raw if v > pixel_threshold)
        frac = changed / total
        return frac, frac, frac

    cx = max(0, min(w - 1, round(click_xy[0] * w / before.width)))
    cy = max(0, min(h - 1, round(click_xy[1] * h / before.height)))
    rx = max(10, round(w * 0.22))
    ry = max(5, round(h * 0.06))
    x0, x1 = max(0, cx - rx), min(w - 1, cx + rx)
    y0, y1 = max(0, cy - ry), min(h - 1, cy + ry)

    local_total = 0
    local_changed = 0
    outer_total = 0
    outer_changed = 0
    for yy in range(h):
        row_off = yy * w
        in_y = y0 <= yy <= y1
        for xx in range(w):
            is_ch = raw[row_off + xx] > pixel_threshold
            if in_y and x0 <= xx <= x1:
                local_total += 1
                if is_ch:
                    local_changed += 1
            else:
                outer_total += 1
                if is_ch:
                    outer_changed += 1

    global_frac = (local_changed + outer_changed) / total
    local_frac = (local_changed / local_total) if local_total else 0.0
    outer_frac = (outer_changed / outer_total) if outer_total else 0.0
    return global_frac, local_frac, outer_frac


def verify_action_effect(
    before: Frame | None,
    after: Frame | None,
    *,
    cmd_verb: str,
    click_xy: tuple[int, int] | None = None,
    target_desc: str = "",
    app_name: str = "",
    user_intent: str = "",
) -> ActionVerification:
    """Assess whether an executed UI action visibly took effect or only selected/stalled."""
    expectation = classify_click_expectation(target_desc, app_name=app_name, user_intent=user_intent)
    sig_before = _fg_signature(before)
    sig_after = _fg_signature(after)
    fg_changed = sig_before is not None and sig_after is not None and sig_before != sig_after

    diffs = compute_region_diffs(before, after, click_xy)
    if diffs is None:
        return ActionVerification(
            outcome="verified_changed" if fg_changed else "unverified",
            screen_changed=fg_changed,
            fg_changed=fg_changed,
            global_diff=0.0,
            local_diff=0.0,
            outer_diff=0.0,
            click_expectation=expectation,
            suggest_double_click=False,
            hint=(
                "Foreground window changed; inspect the latest screen to confirm the target is running as expected."
                if fg_changed
                else "No post-action frame available to auto-verify; inspect the latest screen before claiming success."
            ),
        )

    g_diff, l_diff, o_diff = diffs
    is_single_click = cmd_verb == "click"
    can_suggest_double = is_single_click and expectation != "single"

    # Case 1: Foreground window/title switched or substantial change occurred outside the clicked row.
    if fg_changed or o_diff >= 0.010 or (not is_single_click and g_diff >= 0.004):
        return ActionVerification(
            outcome="verified_changed",
            screen_changed=True,
            fg_changed=fg_changed,
            global_diff=round(g_diff, 4),
            local_diff=round(l_diff, 4),
            outer_diff=round(o_diff, 4),
            click_expectation=expectation,
            suggest_double_click=False,
            hint=(
                "Screen updated after action. Verify on the latest screenshot that the requested effect "
                "(e.g., playback running / window opened / state toggled) actually happened before reporting done."
            ),
        )

    # Case 2: Single click changed pixels ONLY inside the clicked row/icon band (classic row selection!).
    if is_single_click and l_diff >= 0.006 and o_diff < 0.008:
        hint = (
            "VERIFICATION WARNING (selected_only): Single click only highlighted/selected the clicked row/icon; "
            "nothing outside that row changed (e.g., player bar did not start playing / item did not open). "
            + (
                "Retry immediately with DOUBLE-CLICK (`double @\"...\"` or `double x y`) or click an explicit Play/Open button, "
                "then verify on the fresh screenshot before claiming success!"
                if can_suggest_double
                else "Inspect the latest screenshot carefully before reporting success."
            )
        )
        return ActionVerification(
            outcome="selected_only",
            screen_changed=False,
            fg_changed=False,
            global_diff=round(g_diff, 4),
            local_diff=round(l_diff, 4),
            outer_diff=round(o_diff, 4),
            click_expectation=expectation,
            suggest_double_click=can_suggest_double,
            hint=hint,
        )

    # Case 3: Virtually zero visual change across the whole screen.
    if g_diff < 0.003:
        suggest_dbl = can_suggest_double and (expectation == "double" or is_double_click_app(app_name))
        hint = (
            "VERIFICATION WARNING (no_change): Action produced no visible change on screen. "
            "Do NOT claim success! "
            + (
                "This app/target often requires DOUBLE-CLICK (`double @\"...\"` or `double x y`) or an explicit Play/Open button — "
                "retry with double-click or re-check the target on the fresh screenshot."
                if suggest_dbl
                else "Check window focus, re-locate the exact control, or try a keyboard shortcut / double-click."
            )
        )
        return ActionVerification(
            outcome="no_change",
            screen_changed=False,
            fg_changed=False,
            global_diff=round(g_diff, 4),
            local_diff=round(l_diff, 4),
            outer_diff=round(o_diff, 4),
            click_expectation=expectation,
            suggest_double_click=suggest_dbl,
            hint=hint,
        )

    # Case 4: Small local/global change (e.g. a play/pause icon flipped in place).
    return ActionVerification(
        outcome="verified_changed",
        screen_changed=True,
        fg_changed=False,
        global_diff=round(g_diff, 4),
        local_diff=round(l_diff, 4),
        outer_diff=round(o_diff, 4),
        click_expectation=expectation,
        suggest_double_click=False,
        hint="Small visual change detected. Confirm on the latest screenshot that the expected state is actually active before reporting done.",
    )

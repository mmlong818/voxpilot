"""Instant commands: a small English grammar matched before any model call.

    open <app or folder>       -> open "<name>"
    scroll up|down [N]         -> scroll X Y 0 DY   (N notches of 3 lines, default 3)
    next tab | previous tab    -> press control+tab | press control+shift+tab
    zoom in | zoom out         -> press cmd+= | press cmd+-
    press <key chord>          -> press <chord>
    click | double click | right click   -> at the pointer
    type <text>                -> type "<text>"
    again | a little more      -> within 15 s of a scroll: the same scroll
                                  (a little more: half of it)

A match becomes ordinary command lines. The session runs them through the
safety gate and its mode (dry-run, background, drive) exactly like lines a
model wrote. Anything else, including a phrase that only looks like one of
these ("open the settings and turn on dark mode", "type a reply to Anna"),
returns None and goes to the model as before. No model, network or key is
needed for a match.
"""
from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass

from .act.keys import parse_combo
from .commands import MAX_TYPE_CHARS, quote

REPEAT_WINDOW_S = 15.0
NOTCH_PX = 120  # one scroll notch: 3 lines of 40 px in screenshot space
DEFAULT_NOTCHES = 3
MAX_NOTCHES = 30
MAX_OPEN_CHARS = 60

# Words that make a phrase a task for the model rather than an instant command.
_TASKY = re.compile(r"\b(and|then|in|into|on|onto|to|with|for|from|at|about|after|before|until|so|that|which|if)\b|[,;:!?]", re.I)
_ARTICLE = re.compile(r"^(a|an|the|my|some|this|that|new)\b", re.I)
_OPEN_NAME = re.compile(r"^[\w .'&+~/-]+$")
_POLITE = re.compile(r"^(?:please\s+|hey\s+freefall[,\s]+|freefall[,\s]+|can you\s+|could you\s+)+", re.I)
_SCROLL = re.compile(
    r"^scroll\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3})(?:\s+(?:times|notches|steps|lines))?|\s+(a\s+(?:little\s+)?bit|a\s+little|a\s+lot|more))?$",
    re.I,
)
_TAB = re.compile(r"^(?:(?:go|switch)\s+to\s+)?(?:the\s+)?(next|previous|prev)\s+tab$", re.I)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.I)
_CLICK = re.compile(r"^(double[\s-]?click|right[\s-]?click|click)(?:\s+(?:here|there|it|that))?$", re.I)
_REPEAT = re.compile(
    r"^(?:(again|once\s+more|one\s+more\s+time|keep\s+going|keep\s+scrolling|scroll\s+more|more)"
    r"|((?:a\s+)?(?:little|tiny|bit|wee)(?:\s+bit)?\s+more))$",
    re.I,
)

# ------------------------------------------------------------- Chinese grammar
_ZH_POLITE = re.compile(
    r"^(?:(?:请(?:帮我)?|帮我|麻烦(?:帮我)?|帮忙|能不能(?:帮我)?|可以(?:帮我)?|"
    r"嘿\s*(?:voxpilot|freefall)[,，\s]*)\s*)+",
    re.I,
)
_ZH_TRAILING = re.compile(r"(?:吧|呀|哦|谢谢)+$")
_ZH_TASKY = re.compile(r"(?:然后|接着|并且|而且|但是|如果|否则|之后|之前|用来|关于|给.+发|发给|一封|一段|一个|并|[,，;；:：!！?？])")
_ZH_OPEN_NAME = re.compile(r"^[\w\u4e00-\u9fff .'&+~/-]+$")
_ZH_OPEN_STOP = {"它", "这个", "那个", "这里", "那里", "新标签", "新标签页", "标签", "标签页", "窗口", "新窗口"}
_ZH_NUMS: dict[str, int] = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_ZH_CONTEXT_PREFIX = re.compile(
    r"^(?:(?:在|把|将)?(?:当前|这个|该)?(?:网站|网页|页面|浏览器|窗口|文档|pdf|文件|这里|里面)(?:里|内|中|上)?\s*)+",
    re.I,
)
# Explicit page-turning ("向下翻页", "往下翻两页", "向上翻页", "翻下一页", "下一屏") -> PageDown / PageUp.
_ZH_PAGE_TURN = re.compile(
    r"^(?:向|往)?(上|下)(?:翻|切|跳)(?:到)?(?:(\d{1,2}|[一二两三四五六七八九十])\s*)?(?:页|屏)$"
    r"|^(?:翻|切|跳)(?:到)?(上|下)(?:一)?(?:页|屏)$"
    r"|^(?:翻)(?:动)?(\d{1,2}|[一二两三四五六七八九十])\s*(?:页|屏)$"
)
# Smooth mouse-wheel scrolling ("向下滚动", "向下翻", "往下滚3格", "向下滑一点") -> wheel scroll (never full-page jump!).
_ZH_SCROLL = re.compile(
    r"^(?:向|往)(上|下|左|右)(?:滚动|滚|滑动|滑|翻|拉|移动)?"
    r"(?:\s*(一点点|一点儿|一点|一下|稍微|轻轻|少一点|很多|大幅|大一点|多一点)"
    r"|\s*(\d{1,3}|[一二两三四五六七八九十])(?:\s*(?:次|下|行|格))?)?$"
    r"|^(上|下|左|右)(?:滑|翻|滚|拉)(?:动)?"
    r"(?:\s*(一点点|一点儿|一点|一下|稍微|轻轻|少一点|很多|大幅|大一点|多一点)"
    r"|\s*(\d{1,3}|[一二两三四五六七八九十])(?:\s*(?:次|下|行|格))?)?$"
)
_ZH_TAB = re.compile(r"^(?:切(?:换)?到?)?(?:(下|后)|(上|前))一个标签(?:页)?$")
_ZH_NEW_TAB = re.compile(r"^(?:新建|打开一个新|开一个新|新开)标签(?:页)?$")
_ZH_CLOSE_TAB = re.compile(r"^(?:关闭|关掉)(?:当前)?标签(?:页)?$")
_ZH_ZOOM = re.compile(r"^(放大|缩小)(?:一点|一下|页面|屏幕|视图)?$")
_ZH_CLICK = re.compile(
    r"^(?:(双击)|(右键(?:点击)?|右击)|(点击|单击|左键(?:点击)?|点))(?:这里|这儿|那里|那儿|一下|它|那个)?$"
)
_ZH_REPEAT = re.compile(
    r"^(?:(再来(?:一次|一下)?|继续(?:滚动|滚|滑|翻)?|再滚(?:一下)?|再翻(?:一下)?|多滚一点)"
    r"|(再(?:稍微)?一点(?:点|儿)?|稍微再(?:滚|滑|翻)?一点(?:点|儿)?))$"
)
_ZH_OPEN = re.compile(r"^(?:打开|启动|运行|开启|调出|点开|切换到|切到)(?:一下)?\s*(.+)$")
_ZH_CLOSE_PAGE = re.compile(
    r"^(?:关闭|关掉|退出|退掉)(?:一下)?(?:当前|这个|该)?(?:页面|网页)$"
    r"|^把(?:当前|这个|该)?(?:页面|网页)(?:关闭|关掉|关了|退出|退掉)$"
)
_ZH_CLOSE_WINDOW = re.compile(
    r"^(?:关闭|关掉|退出|退掉)(?:一下)?(?:当前|这个|该)?(?:窗口|软件|应用|程序|画面|界面|它)?$"
    r"|^把(?:当前|这个|该)?(?:窗口|软件|应用|程序|它)(?:关闭|关掉|关了|退出|退掉)$"
)
_ZH_FORCE_QUIT_CURRENT = re.compile(
    r"^(?:彻底|完全|强行|强制|后台)(?:关闭|关掉|退出|退掉|结束)(?:一下)?(?:当前|这个|该)?(?:窗口|软件|应用|程序|进程)?$"
    r"|^把(?:当前|这个|该)?(?:软件|应用|程序)(?:彻底|完全)(?:关闭|关掉|关了|退出|退掉)$"
)
_ZH_FORCE_QUIT_APP = re.compile(
    r"^(?:(?:彻底|完全|强行|强制)(?:关闭|关掉|退出|退掉|结束)|结束)"
    r"(?:一下)?(?:后台(?:驻留)?的?|右下角(?:托盘|图标)?(?:驻留)?的?|托盘(?:里|中)?(?:驻留)?的?|我的)?\s*(.+?)\s*(?:进程|程序|软件|应用|图标)?$"
    r"|^(?:关闭|关掉|退出|退掉)(?:一下)?(?:后台(?:驻留)?的?|右下角(?:托盘|图标)?(?:驻留)?的?|托盘(?:里|中)?(?:驻留)?的?)\s*(.+?)\s*(?:进程|程序|软件|应用|图标)?$"
    r"|^把(?:后台(?:驻留)?的?|右下角(?:托盘|图标)?(?:驻留)?的?|托盘(?:里|中)?(?:驻留)?的?)\s*(.+?)\s*(?:进程|程序|软件|应用|图标)?(?:彻底|完全)?(?:关闭|关掉|关了|退出|退掉|结束)$"
    r"|^把(?:我的)?\s*(.+?)\s*(?:进程|程序|软件|应用)?(?:彻底|完全|强行|强制)(?:关闭|关掉|关了|退出|退掉|结束)$"
)
_ZH_CLOSE_APP = re.compile(
    r"^(?:关闭|关掉|退出|退掉)(?:一下)?(?:我的|这个|那个|本地的?)?\s*(.+?)$"
    r"|^把(?:我的|这个|那个|本地的?)?\s*(.+?)\s*(?:关闭|关掉|关了|退出|退掉)$"
)
_ZH_TYPE = re.compile(r"^(?:输入|打字|键入|写入|填(?:入|写)?)\s*[：:]?\s*(.+)$")
_ZH_PRESS = re.compile(r"^(?:按下?|敲(?:一下)?)\s*(.+)$")
_ZH_KEY_ALIASES: dict[str, str] = {
    "回车": "return", "回车键": "return", "换行": "return",
    "空格": "space", "空格键": "space",
    "退格": "backspace", "退格键": "backspace",
    "删除": "delete", "删除键": "delete",
    "退出": "escape", "退出键": "escape",
    "制表符": "tab", "切换键": "tab",
    "上": "up", "上键": "up", "上方向键": "up",
    "下": "down", "下键": "down", "下方向键": "down",
    "左": "left", "左键": "left", "左方向键": "left",
    "右": "right", "右键": "right", "右方向键": "right",
    "上一页": "pageup", "下一页": "pagedown",
    "行首": "home", "行尾": "end",
    "f5": "f5",
}


def _primary_mod() -> str:
    return "control" if sys.platform == "win32" else "cmd"


_DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,12}(?:/[^\s]*)?$", re.I)


def safe_open_url(raw: str) -> str | None:
    """Validate and normalize a web/mail link for gated `open` (ONLY http, https, mailto).

    Never allows file:, javascript:, cmd:, ms-msdt:, or arbitrary URI schemes.
    """
    from urllib.parse import urlsplit

    s = (raw or "").strip().strip("<>\"'「」『』")
    if not s or any(ch.isspace() for ch in s) or len(s) > 256:
        return None
    low = s.lower()
    if low.startswith(("http://", "https://", "mailto:")):
        parts = urlsplit(s)
        if parts.scheme in ("http", "https") and parts.netloc:
            return s
        if parts.scheme == "mailto" and "@" in parts.path:
            return s
        return None
    if _DOMAIN_RE.match(s) and not low.endswith((".exe", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".lnk", ".app")):
        return "https://" + s
    return None


def _parse_zh_num(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    return _ZH_NUMS.get(token)


class InstantError(ValueError):
    """A matched command that cannot run here; the message is for the user."""


@dataclass(frozen=True)
class Intent:
    kind: str  # open | close | scroll | press | click | type | repeat | multi
    text: str = ""  # open/close: target name; type: text
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    button: str = "left"
    count: int = 1
    scale: float = 1.0  # repeat: 1 = again, 0.5 = a little more
    lines: tuple[str, ...] = ()  # multi: pre-built command lines
    force: bool = False  # close: True for tray/background force quit


def _clean(text: str) -> str:
    s = text.strip().replace("’", "'")
    s = _POLITE.sub("", s)
    s = _ZH_POLITE.sub("", s)
    s = re.sub(r"\s+please$", "", s, flags=re.I)
    s = s.rstrip(" .!。！？").strip()
    s = _ZH_TRAILING.sub("", s).strip()
    return s


def _quoted(s: str) -> str | None:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'“":
        return s[1:-1]
    if len(s) >= 2 and (s[0], s[-1]) in {("“", "”"), ("‘", "’"), ("「", "」"), ("『", "』")}:
        return s[1:-1]
    return None


def _match_zh(s: str, *, last_scroll: tuple[float, int, int] | None, now: float | None) -> Intent | None:
    # Strip natural Chinese page/window prefixes like "在网站内向下翻" -> "向下翻".
    s_ctx = _ZH_CONTEXT_PREFIX.sub("", s).strip() or s
    # 1. Direct Chinese shortcut words (go through SafetyGate like any press).
    mod = _primary_mod()
    back_keys = ("option", "left") if sys.platform == "win32" else ("cmd", "[")
    fwd_keys = ("option", "right") if sys.platform == "win32" else ("cmd", "]")
    top_keys = ("control", "home") if sys.platform == "win32" else ("cmd", "up")
    bot_keys = ("control", "end") if sys.platform == "win32" else ("cmd", "down")
    direct_shortcuts: dict[str, tuple[str, ...]] = {
        "复制": (mod, "c"),
        "复制一下": (mod, "c"),
        "粘贴": (mod, "v"),
        "粘贴一下": (mod, "v"),
        "剪切": (mod, "x"),
        "撤销": (mod, "z"),
        "撤回": (mod, "z"),
        "重做": (mod, "y") if sys.platform == "win32" else (mod, "shift", "z"),
        "恢复撤销": (mod, "y") if sys.platform == "win32" else (mod, "shift", "z"),
        "全选": (mod, "a"),
        "全部选中": (mod, "a"),
        "选中全部": (mod, "a"),
        "保存": (mod, "s"),
        "查找": (mod, "f"),
        "页内查找": (mod, "f"),
        "刷新": (mod, "r"),
        "刷新一下": (mod, "r"),
        "刷新页面": (mod, "r"),
        "刷新网页": (mod, "r"),
        "重新加载": (mod, "r"),
        "强制刷新": (mod, "shift", "r"),
        "后退": back_keys,
        "返回上一页": back_keys,
        "退回": back_keys,
        "前进": fwd_keys,
        "前进一页": fwd_keys,
        "恢复标签": (mod, "shift", "t"),
        "重新打开标签": (mod, "shift", "t"),
        "地址栏": (mod, "l"),
        "聚焦地址栏": (mod, "l"),
        "选中地址栏": (mod, "l"),
        "回车": ("return",),
        "下一页": ("pagedown",),
        "翻一页": ("pagedown",),
        "往下翻一页": ("pagedown",),
        "向下翻一页": ("pagedown",),
        "上一页": ("pageup",),
        "往上翻一页": ("pageup",),
        "向上翻一页": ("pageup",),
        "回到顶部": top_keys,
        "返回顶部": top_keys,
        "滚到顶部": top_keys,
        "翻到顶部": top_keys,
        "翻到最上面": top_keys,
        "滚到底部": bot_keys,
        "翻到底部": bot_keys,
        "拉到底部": bot_keys,
        "翻到最下面": bot_keys,
    }
    if s in direct_shortcuts:
        return Intent("press", keys=direct_shortcuts[s])
    if s_ctx in direct_shortcuts:
        return Intent("press", keys=direct_shortcuts[s_ctx])

    multi_shortcuts: dict[str, tuple[str, ...]] = {
        "全选复制": (f"press {mod}+a", f"press {mod}+c"),
        "全选删除": (f"press {mod}+a", "press backspace"),
        "清空输入框": (f"press {mod}+a", "press backspace"),
        "清空内容": (f"press {mod}+a", "press backspace"),
    }
    if s_ctx in multi_shortcuts:
        return Intent("multi", lines=multi_shortcuts[s_ctx])

    # 2. Type ("输入 ...", "打字 ...", "键入 ...", "输入 xxx 并回车")
    m = _ZH_TYPE.match(s)
    if m:
        rest = m.group(1).strip()
        if not rest:
            return None
        press_enter = False
        m_enter = re.match(r"^(.+?)\s*(?:并(?:按)?回车|然后回车|加回车)$", rest)
        if m_enter:
            rest = m_enter.group(1).strip()
            press_enter = True
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            body = rest
            if (
                _ZH_TASKY.search(body)
                or _TASKY.search(body)
                or re.match(r"^(?:给|为|帮|一[封段个条句篇]|我[的们]|这[个段句]|那[个段句])", body)
            ):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        if press_enter:
            return Intent("multi", lines=(f"type {quote(body)}", "press return"))
        return Intent("type", text=body)

    # 3a. Explicit page-turning ("向下翻页", "往下翻2页", "向上翻页", "翻下一页") -> PageDown / PageUp.
    for cand in (s, s_ctx):
        m = _ZH_PAGE_TURN.match(cand)
        if m:
            direction = m.group(1) or m.group(3) or "下"
            count_tok = m.group(2) or m.group(4)
            pages = 1
            if count_tok:
                parsed_p = _parse_zh_num(count_tok)
                if parsed_p is None or not 1 <= parsed_p <= 10:
                    return None
                pages = parsed_p
            key = "pagedown" if direction == "下" else "pageup"
            if pages == 1:
                return Intent("press", keys=(key,))
            return Intent("multi", lines=tuple(f"press {key}" for _ in range(pages)))

    # 3b. Smooth mouse-wheel scrolling ("向下滚动", "向下翻", "往下滚5次", "上滑一点", "往左滑", ...)
    for cand in (s, s_ctx):
        m = _ZH_SCROLL.match(cand)
        if m:
            direction = m.group(1) or m.group(4)
            mag_tok = m.group(2) or m.group(5)
            count_tok = m.group(3) or m.group(6)
            notches = DEFAULT_NOTCHES
            if count_tok:
                parsed_n = _parse_zh_num(count_tok)
                if parsed_n is None or not 1 <= parsed_n <= MAX_NOTCHES:
                    return None
                notches = parsed_n
            elif mag_tok:
                notches = 8 if mag_tok in {"很多", "大幅", "大一点", "多一点"} else (DEFAULT_NOTCHES if mag_tok == "一下" else 1)
            if direction in {"上", "下"}:
                sign = 1 if direction == "下" else -1
                return Intent("scroll", dy=sign * notches * NOTCH_PX)
            sign = 1 if direction == "右" else -1
            return Intent("scroll", dx=sign * notches * NOTCH_PX)

    # 4. Tabs & zoom
    m = _ZH_TAB.match(s_ctx)
    if m:
        keys = ("control", "tab") if m.group(1) else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    if _ZH_NEW_TAB.match(s_ctx):
        return Intent("press", keys=(mod, "t"))

    if _ZH_CLOSE_TAB.match(s_ctx):
        return Intent("press", keys=(mod, "w"))

    m = _ZH_ZOOM.match(s_ctx)
    if m:
        return Intent("press", keys=(mod, "=") if m.group(1) == "放大" else (mod, "-"))

    # 5. Click ("点击这里", "双击", "右键点击")
    m = _ZH_CLICK.match(s_ctx)
    if m:
        if m.group(1):
            return Intent("click", count=2)
        if m.group(2):
            return Intent("click", button="right")
        # Bare single character "点" without target is too ambiguous.
        if s_ctx == "点":
            return None
        return Intent("click")

    # 6. Repeat last scroll within REPEAT_WINDOW_S
    m = _ZH_REPEAT.match(s_ctx)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)

    # 7. Press ("按 ctrl+c", "按下回车", "按 alt+tab")
    m = _ZH_PRESS.match(s_ctx)
    if m:
        rest = m.group(1).strip()
        if rest in _ZH_KEY_ALIASES:
            keys = parse_combo(_ZH_KEY_ALIASES[rest])
            return Intent("press", keys=tuple(keys)) if keys else None
        raw_parts = [p for p in re.split(r"[\s+＋]+", rest) if p]
        if raw_parts and len(raw_parts) <= 5:
            mapped = [_ZH_KEY_ALIASES.get(p, p) for p in raw_parts]
            keys = parse_combo("+".join(mapped))
            if keys is not None:
                return Intent("press", keys=tuple(keys))
        return None

    # 8. Close / Quit (0ms instant: page/tab, expanded window, named app, or background/tray force-quit!)
    if _ZH_FORCE_QUIT_CURRENT.match(s):
        return Intent("close", text="current", force=True)
    if _ZH_CLOSE_PAGE.match(s):
        return Intent("close", text="tab", force=False)
    if _ZH_CLOSE_WINDOW.match(s):
        return Intent("close", text="window", force=False)

    def _clean_close_target(raw_name: str) -> str | None:
        name = re.sub(r"^(?:我的|本机|本地的?|电脑里的?|这个|那个)\s*", "", (raw_name or "").strip()).strip()
        name = re.sub(r"(?:应用|软件|程序|客户端|窗口|图标|进程)$", "", name).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _ZH_OPEN_NAME.match(name)
            or _ZH_TASKY.search(name)
            or _TASKY.search(name)
            or "的" in name
            or name in _ZH_OPEN_STOP
            or name.lower() in {"tab", "window", "it", "this", "that"}
        ):
            return None
        return name

    m = _ZH_FORCE_QUIT_APP.match(s)
    if m:
        raw_t = next((g for g in m.groups() if g), "")
        cleaned_t = _clean_close_target(raw_t)
        if cleaned_t:
            return Intent("close", text=cleaned_t, force=True)

    m = _ZH_CLOSE_APP.match(s)
    if m:
        raw_t = next((g for g in m.groups() if g), "")
        cleaned_t = _clean_close_target(raw_t)
        if cleaned_t:
            return Intent("close", text=cleaned_t, force=False)

    # 9. Open ("打开 记事本", "打开 Chrome", "打开我的网龙99游", "打开 https://openai.com", "打开 github.com")
    m = _ZH_OPEN.match(s)
    if m:
        raw_target = m.group(1).strip()
        # Direct URL ("打开 网址 github.com" / "打开 https://...")
        url_cand = re.sub(r"^(?:网址|网页|链接)\s*", "", raw_target).strip()
        url = safe_open_url(url_cand)
        if url is not None:
            return Intent("open", text=url)
        # If the user explicitly mentions a web-based service ("网页邮箱", "网页的邮件", "网页版微信"),
        # still check local AppCatalog first via Session.start() / planner instead of blindly failing instant open.
        if re.match(r"^(?:网页版|网页的|网站)", raw_target):
            return None
        stripped_lead = re.sub(r"^(?:我的|本机|本地的?|电脑里的?|这个|那个)\s*", "", raw_target).strip()
        name = re.sub(r"(?:应用|软件|程序|客户端|文件夹)$", "", stripped_lead).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _ZH_OPEN_NAME.match(name)
            or _ZH_TASKY.search(name)
            or _TASKY.search(name)
            or "的" in name
            or name in _ZH_OPEN_STOP
            or name.lower() in {"tab", "window", "it", "this", "that"}
        ):
            return None
        return Intent("open", text=name)

    return None


def match(text: str, *, last_scroll: tuple[float, int, int] | None = None, now: float | None = None) -> Intent | None:
    """The instant command `text` asks for, or None (send it to the model).

    `last_scroll` is (time, dx, dy) of the last scroll that ran in this
    session; "again" and "a little more" match only within 15 s of it.
    """
    if not isinstance(text, str) or "\n" in text.strip() or len(text) > MAX_TYPE_CHARS + 16:
        return None
    s = _clean(text)
    if not s:
        return None
    low = s.lower()
    verb, _, rest = s.partition(" ")
    verb = verb.lower()
    rest = rest.strip()

    # English 0ms browser/editing shortcuts (go through SafetyGate like any press).
    mod = _primary_mod()
    back_keys = ("option", "left") if sys.platform == "win32" else ("cmd", "[")
    fwd_keys = ("option", "right") if sys.platform == "win32" else ("cmd", "]")
    en_shortcuts: dict[str, tuple[str, ...]] = {
        "find": (mod, "f"),
        "go back": back_keys,
        "back": back_keys,
        "go forward": fwd_keys,
        "forward": fwd_keys,
        "reload": (mod, "r"),
        "reload page": (mod, "r"),
        "refresh": (mod, "r"),
        "refresh page": (mod, "r"),
        "select all": (mod, "a"),
        "copy": (mod, "c"),
        "paste": (mod, "v"),
        "cut": (mod, "x"),
        "undo": (mod, "z"),
        "redo": (mod, "y") if sys.platform == "win32" else (mod, "shift", "z"),
        "new tab": (mod, "t"),
        "close tab": (mod, "w"),
        "page down": ("pagedown",),
        "next page": ("pagedown",),
        "page up": ("pageup",),
        "previous page": ("pageup",),
        "prev page": ("pageup",),
    }
    if low in en_shortcuts:
        return Intent("press", keys=en_shortcuts[low])

    # English 0ms close / quit commands (page, window, named app, or tray/background force quit)
    if low in {"close page", "exit page"}:
        return Intent("close", text="tab", force=False)
    if low in {"close", "close window", "close this window", "close app", "exit window"}:
        return Intent("close", text="window", force=False)
    if low in {"force quit", "quit app", "quit window"}:
        return Intent("close", text="current", force=True)
    if low.startswith("force quit ") and len(low) > 11:
        name = re.sub(r"^(the|my)\s+", "", s[11:].strip(), flags=re.I).strip()
        name = re.sub(r"\s+(app|application|window)$", "", name, flags=re.I).strip()
        if name and len(name) <= MAX_OPEN_CHARS and _OPEN_NAME.match(name) and not _TASKY.search(name):
            return Intent("close", text=name, force=True)
    if verb in {"close", "quit"} and rest:
        force = verb == "quit"
        name = re.sub(r"^(the|my)\s+", "", rest, flags=re.I).strip()
        name = re.sub(r"\s+(app|application|window)$", "", name, flags=re.I).strip()
        if (
            name
            and len(name) <= MAX_OPEN_CHARS
            and len(name.split()) <= 4
            and _OPEN_NAME.match(name)
            and not _ARTICLE.match(name)
            and not _TASKY.search(name)
            and name.lower() not in {"tab", "window", "page", "it", "this", "that"}
        ):
            return Intent("close", text=name, force=force)

    if verb == "type" and rest:
        q = _quoted(rest)
        if q is not None:
            body = q
        else:
            # Unquoted: literal text only when it does not read like a task
            # ("type a reply to Anna" goes to the model; quote it to type it).
            body = rest
            if _ARTICLE.match(body) or _TASKY.search(body):
                return None
        if not body or len(body) > MAX_TYPE_CHARS or "\n" in body or not body.isprintable():
            return None
        return Intent("type", text=body)

    if verb == "open" and rest:
        url = safe_open_url(rest)
        if url is not None:
            return Intent("open", text=url)
        name = re.sub(r"^(the|my)\s+", "", rest, flags=re.I).strip()
        name = re.sub(r"\s+(app|application)$", "", name, flags=re.I).strip()
        name = re.sub(r"\s+folder$", "", name, flags=re.I).strip()
        if (
            not name
            or len(name) > MAX_OPEN_CHARS
            or len(name.split()) > 4
            or not _OPEN_NAME.match(name)
            or _ARTICLE.match(name)
            or _TASKY.search(name)
            or name.lower() in {"tab", "window", "it", "this", "that", "up", "a new tab", "new tab"}
        ):
            return None
        return Intent("open", text=name)

    m = _SCROLL.match(low)
    if m:
        sign = 1 if m.group(1) == "down" else -1
        notches = DEFAULT_NOTCHES
        if m.group(2):
            notches = int(m.group(2))
            if not 1 <= notches <= MAX_NOTCHES:
                return None
        elif m.group(3):
            word = m.group(3)
            notches = 8 if "lot" in word else DEFAULT_NOTCHES if word == "more" else 1
        return Intent("scroll", dy=sign * notches * NOTCH_PX)

    m = _TAB.match(low)
    if m:
        keys = ("control", "tab") if m.group(1) == "next" else ("control", "shift", "tab")
        return Intent("press", keys=keys)

    m = _ZOOM.match(low)
    if m:
        mod = _primary_mod()
        return Intent("press", keys=(mod, "=") if m.group(1) == "in" else (mod, "-"))

    if verb == "press" and rest:
        chord = re.sub(r"^(the\s+)", "", rest, flags=re.I)
        chord = re.sub(r"\s+(key|keys)$", "", chord, flags=re.I).strip()
        words = chord.replace("+", " ").split()
        if not words or len(words) > 5:
            return None
        keys = parse_combo("+".join(words))
        if keys is None:
            return None
        return Intent("press", keys=tuple(keys))

    m = _CLICK.match(low)
    if m:
        word = m.group(1).replace("-", "").replace(" ", "")
        if word == "doubleclick":
            return Intent("click", count=2)
        if word == "rightclick":
            return Intent("click", button="right")
        return Intent("click")

    m = _REPEAT.match(low)
    if m and last_scroll is not None and now is not None:
        t, dx, dy = last_scroll
        if 0 <= now - t <= REPEAT_WINDOW_S and (dx or dy):
            return Intent("repeat", dx=dx, dy=dy, scale=0.5 if m.group(2) else 1.0)

    return _match_zh(s, last_scroll=last_scroll, now=now)


def _scaled(v: int, k: float) -> int:
    """`v` times `k`, at least one 40 px line, same direction."""
    if not v:
        return 0
    return int(math.copysign(max(40, round(abs(v) * k)), v))


def plan(intent: Intent, width: int, height: int, pointer: tuple[int, int] | None = None) -> list[str]:
    """Command lines for `intent` on a frame of `width` x `height` pixels.

    `pointer` is the user's pointer in that frame's pixels, or None when it
    is unknown or outside the frame. Scrolls land at the pointer when known
    (the pointer then does not jump), else at the frame centre. A click
    needs the pointer.
    """
    if width <= 0 or height <= 0:
        raise InstantError("no screen frame yet")
    if pointer is not None and not (0 <= pointer[0] < width and 0 <= pointer[1] < height):
        pointer = None
    x, y = pointer if pointer is not None else (width // 2, height // 2)
    k = intent.kind
    if k == "multi":
        return list(intent.lines)
    if k == "scroll":
        return [f"scroll {x} {y} {intent.dx} {intent.dy}"]
    if k == "repeat":
        return [f"scroll {x} {y} {_scaled(intent.dx, intent.scale)} {_scaled(intent.dy, intent.scale)}"]
    if k == "press":
        return ["press " + "+".join(intent.keys)]
    if k == "type":
        return ["type " + quote(intent.text)]
    if k == "open":
        return ["open " + quote(intent.text)]
    if k == "close":
        verb = "quit" if intent.force else "close"
        return [f"{verb} " + quote(intent.text or ("current" if intent.force else "window"))]
    if k == "click":
        if pointer is None:
            raise InstantError("Point at what to click, then hold the talk keys and say “click”: "
                               "the pointer is not over the screen Freefall sees.")
        if intent.count == 2:
            return [f"double {x} {y}"]
        return [f"click {x} {y}" + (" right" if intent.button == "right" else "")]
    raise InstantError(f"unknown instant command {k!r}")


def pointer_in_frame(gx: float, gy: float, frame, displays: dict) -> tuple[int, int] | None:
    """Global Quartz point -> pixels of `frame`, or None when outside it.

    A cropped frame (target-app capture) carries `region` [x, y, w, h] in
    global points; a whole-display frame maps through its display's origin
    and size from `session.create`.
    """
    if not (isinstance(gx, (int, float)) and isinstance(gy, (int, float)) and math.isfinite(gx) and math.isfinite(gy)):
        return None
    region = frame.meta.get("region")
    if isinstance(region, list) and len(region) == 4 and all(isinstance(v, (int, float)) for v in region):
        ox, oy, w_pt, h_pt = region
    else:
        d = displays.get(frame.meta.get("display"))
        if not d:
            return None
        try:
            ox, oy = float(d["origin"][0]), float(d["origin"][1])
            w_pt, h_pt = float(d["width_pt"]), float(d["height_pt"])
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    if not (w_pt > 0 and h_pt > 0):
        return None
    lx, ly = gx - ox, gy - oy
    if not (0 <= lx < w_pt and 0 <= ly < h_pt):
        return None
    return int(lx * frame.width / w_pt), int(ly * frame.height / h_pt)

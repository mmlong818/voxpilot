"""Chinese-aware numeral normalization, phonetic folding, and fuzzy matching.

Designed so spoken Chinese STT variations like:
  - "网龙九十九游" / "网龙玖拾玖游" / "网龙九九游" / "网龙99游"  -> match "网龙99U"
  - "三六零浏览器" / "三百六十浏览器"                           -> match "360浏览器"
  - "网易幺六三邮箱" / "网易一六三邮箱"                         -> match "网易163邮箱"
  - "扣扣音乐"                                                 -> match "QQ音乐"
reliably resolve to the user's local installed app or bookmarked site.
"""
from __future__ import annotations

import difflib
import re

_CN_DIGITS: dict[str, int] = {
    "零": 0, "〇": 0, "洞": 0,
    "一": 1, "壹": 1, "幺": 1,
    "二": 2, "贰": 2, "两": 2, "兩": 2,
    "三": 3, "叁": 3,
    "四": 4, "肆": 4,
    "五": 5, "伍": 5,
    "六": 6, "陆": 6,
    "七": 7, "柒": 7,
    "八": 8, "捌": 8,
    "九": 9, "玖": 9,
}
_CN_UNITS: dict[str, int] = {
    "十": 10, "拾": 10,
    "百": 100, "佰": 100,
    "千": 1000, "仟": 1000,
    "万": 10000, "萬": 10000,
}

# Match runs of Chinese numerals (at least 2 chars, OR a single uppercase financial numeral / 幺).
# Avoid converting standalone everyday words like "一个", "一下", "一起", "第一".
_CN_NUM_RUN_RE = re.compile(
    r"[零〇一壹幺二贰两兩三叁四肆五伍六陆七柒八捌九玖十拾百佰千仟万萬]{2,}"
    r"|[壹贰叁肆伍陆柒捌玖拾佰仟]"
)
_COMMON_NON_NUM_PHRASES = frozenset({
    "一下", "一个", "一起", "一点", "一些", "一定", "一般", "一样", "一直", "一边", "一共",
    "两下", "两个", "两点", "两次", "三下", "一下儿",
})
_NON_ALNUM_RE = re.compile(r"[\s\-_.:：/\\()（）\[\]【】·•'\"“”‘’]+")
_DIGITS_RE = re.compile(r"\d+")


def _parse_cn_numeral_run(token: str) -> str:
    """Convert a Chinese numeral run to Arabic digits (supports both place-value and digit-by-digit)."""
    if not token or token in _COMMON_NON_NUM_PHRASES:
        return token
    # Pure digit-by-digit sequence (e.g. "九九" -> "99", "三六零" -> "360", "幺六三" -> "163").
    if all(ch in _CN_DIGITS for ch in token):
        return "".join(str(_CN_DIGITS[ch]) for ch in token)

    # Place-value sequence (e.g. "九十九" -> 99, "三百六十" -> 360, "二十四" -> 24, "十二" -> 12).
    total = 0
    section = 0
    num = 0
    has_unit = False
    for ch in token:
        if ch in _CN_DIGITS:
            d = _CN_DIGITS[ch]
            if d == 0:
                num = 0
            else:
                num = d
        elif ch in _CN_UNITS:
            has_unit = True
            unit = _CN_UNITS[ch]
            if unit == 10000:
                section = (section + num) * unit
                total += section
                section = 0
                num = 0
            else:
                if num == 0 and unit == 10 and section == 0 and total == 0:
                    num = 1
                section += num * unit
                num = 0
        else:
            return token
    value = total + section + num
    if not has_unit:
        return token
    return str(value)


def cn_numerals_to_arabic(text: str) -> str:
    """Convert spoken/formal Chinese numerals inside `text` to Arabic digits."""
    if not text:
        return ""

    def _repl(match: re.Match[str]) -> str:
        tok = match.group(0)
        # Skip single "一/二/十" etc. (already excluded by regex except formal uppercase).
        return _parse_cn_numeral_run(tok)

    return _CN_NUM_RUN_RE.sub(_repl, text)


def normalize_entity(text: str) -> str:
    """Canonical compact form: Arabic numerals + lowercase + stripped punctuation/spaces."""
    s = cn_numerals_to_arabic((text or "").strip())
    s = s.lower()
    s = _NON_ALNUM_RE.sub("", s)
    return s


# Common Chinese STT homophones & brand aliases in app & site names.
_PHONETIC_RULES: tuple[tuple[str, str], ...] = (
    ("哔哩哔哩", "bilibili"),
    ("比哩比哩", "bilibili"),
    ("b站", "bilibili"),
    ("扣扣", "qq"),
    ("丘丘", "qq"),
    ("维皮埃斯", "wps"),
    ("皮匹提", "ppt"),
    ("网龙", "netdragon"),
)
_CORE_TOKEN_RE = re.compile(r"[a-z]+\d+[a-z]*|\d+[a-z]+|\d{3,}")


def phonetic_fold(text: str) -> str:
    """Secondary phonetic-folded form bridging common Chinese STT homophones (e.g. '99游' <-> '99u')."""
    s = normalize_entity(text)
    if not s:
        return ""
    for src, dst in _PHONETIC_RULES:
        if src in s:
            s = s.replace(src, dst)
    # Only fold trailing or digit-adjacent '游/优/由' -> 'u' so unrelated words like "旅游" aren't distorted.
    s = re.sub(r"(\d)[游优由幽悠]", r"\1u", s)
    s = re.sub(r"[游优由幽悠]$", "u", s)
    return s


def _bigrams(s: str) -> set[str]:
    if len(s) < 2:
        return {s} if s else set()
    return {s[i : i + 2] for i in range(len(s) - 1)}


def fuzzy_score(query: str, candidate: str) -> float:
    """Return a [0.0, 1.0] similarity score between spoken `query` and local `candidate`."""
    q = normalize_entity(query)
    c = normalize_entity(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0

    qf = phonetic_fold(query)
    cf = phonetic_fold(candidate)
    if qf and cf and qf == cf:
        return 0.97

    # Exact numeral conflict guard: if BOTH contain explicit digits and share NONE (e.g. "360" vs "163"),
    # strongly penalize so unrelated numbered apps never cross-match.
    q_nums = set(_DIGITS_RE.findall(q))
    c_nums = set(_DIGITS_RE.findall(c))
    num_bonus = 0.0
    if q_nums and c_nums:
        if q_nums & c_nums:
            num_bonus = 0.12
        else:
            return 0.0

    # Distinctive alphanumeric core token match (e.g. "99u" shared by "网龙99游" and "NetDragon 99U 客户端" / "99U办公 3.2.1").
    _SUB_NUM_ALPHA = re.compile(r"\d+[a-z]+")
    q_core = {tok for tok in (_CORE_TOKEN_RE.findall(qf) + _SUB_NUM_ALPHA.findall(qf)) if len(tok) >= 3}
    c_core = {tok for tok in (_CORE_TOKEN_RE.findall(cf) + _SUB_NUM_ALPHA.findall(cf)) if len(tok) >= 3}
    core_overlap = q_core & c_core
    core_floor = 0.0
    if core_overlap:
        # Tokens with BOTH digits and letters (like "99u", "win11") are highly distinctive.
        if any(any(ch.isalpha() for ch in t) and any(ch.isdigit() for ch in t) for t in core_overlap):
            core_floor = 0.88
        else:
            core_floor = 0.78

    # Clean substring match on normalized or phonetic-folded strings.
    for a, b in ((q, c), (qf, cf)):
        if len(a) >= 2 and len(b) >= 2 and (a in b or b in a):
            short, long = (a, b) if len(a) <= len(b) else (b, a)
            ratio = len(short) / max(1, len(long))
            # Avoid tiny 2-char substring matching a huge 20-char unrelated name unless digits also align.
            if ratio >= 0.35 or num_bonus > 0 or core_floor > 0:
                return max(core_floor, min(0.95, 0.78 + 0.16 * ratio + num_bonus * 0.5))

    # Combined bigram Dice + SequenceMatcher on both normalized and phonetic-folded forms.
    best = core_floor
    for a, b in ((q, c), (qf, cf)):
        if not a or not b:
            continue
        seq = difflib.SequenceMatcher(None, a, b).ratio()
        ba, bb = _bigrams(a), _bigrams(b)
        dice = (2.0 * len(ba & bb) / (len(ba) + len(bb))) if (ba and bb) else 0.0
        # Character-set overlap helps short 3-5 char Chinese names with one homophone substitution.
        ca, cb = set(a), set(b)
        char_overlap = len(ca & cb) / max(len(ca), len(cb))
        score = 0.45 * seq + 0.35 * dice + 0.20 * char_overlap + num_bonus
        if score > best:
            best = score
    return min(0.94, round(best, 4))

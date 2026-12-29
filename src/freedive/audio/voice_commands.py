"""Conservative corrections for explicit spoken commands, never dictated text.

Whisper's small Chinese model can confuse short app names (for example
「计算器」 and the non-word「击断器」). Correct only a complete app name after
an explicit open verb. Pinyin is used only to identify established Windows
apps; arbitrary shortcuts are never guessed or launched from this module.
"""
from __future__ import annotations

from functools import lru_cache
import re


# Target names understood by the local launcher and their ordinary spellings
# that must remain untouched. A timer is intentionally NOT a calculator.
_APPS = (
    "计算器", "计时器", "秒表", "计算机", "记事本", "画图", "画板", "浏览器",
    "设置", "资源管理器", "文件资源管理器", "任务管理器", "进程管理器", "控制面板", "截图工具",
    "资源监视器", "性能监视器", "设备管理器", "磁盘管理", "服务管理器", "事件查看器",
    "注册表编辑器", "注册表", "终端", "命令提示符", "命令提示符窗口", "命令行",
    "剪映", "剪映专业版", "微信", "豆包", "网易云音乐", "谷歌浏览器", "火狐浏览器",
    "Edge", "Edge浏览器", "Chrome", "Chrome浏览器", "Firefox", "bilibili",
)
_PROTECTED = frozenset(_APPS) | frozenset({
    "计算题", "记事簿", "画图板", "设计器", "流量器", "调节器",
})
_BASE_TARGETS = tuple(name for name in _APPS if name not in ("计时器", "秒表", "计算机", "命令提示符窗口"))
_POLITE = r"(?:(?:请|麻烦|麻烦你|可以|能不能|帮我|给我|我要|我想)\s*)*"
_OPEN = re.compile(
    rf"^{_POLITE}(?:打开|启动|运行|关闭|关掉|关上|退出|切换到|切到|切回)\s*(?:一下|我的|这个|那个)?\s*"
    r"(?P<name>[A-Za-z\u3400-\u9fff][A-Za-z0-9_\-\u3400-\u9fff ]{1,18}?)"
    r"(?=$|[，,。.!！?？、；;\n]|\s*(?:并|然后|接着|帮我|给我|里面|里的|计算|算一下|算|输入|搜索))"
)
_SUFFIX = re.compile(r"(?:客户端|桌面版|网页版|软件|程序|应用|工具|窗口)$")
_CJK_ONLY = re.compile(r"^[\u3400-\u9fff]+$")


@lru_cache(maxsize=1)
def _all_targets() -> tuple[str, ...]:
    """Combine core spoken targets with win_open's canonical Chinese app/tool/settings names."""
    seen: set[str] = set()
    out: list[str] = []

    def _add(name: str) -> None:
        clean = (name or "").strip()
        if not clean or clean in seen or clean in ("计时器", "秒表", "计算机", "命令提示符窗口"):
            return
        if _CJK_ONLY.match(clean) and len(clean) >= 2:
            seen.add(clean)
            out.append(clean)

    for item in _BASE_TARGETS:
        _add(item)
    try:
        from ..act import win_open
        for mapping in (win_open._APP_ALIASES, win_open._SYSTEM_TOOLS, win_open._SETTINGS_URIS):
            for key in mapping:
                _add(key)
    except Exception:
        pass
    return tuple(out)


@lru_cache(maxsize=512)
def _syllables(word: str) -> tuple[tuple[str, str], ...] | None:
    try:
        from pypinyin import Style, lazy_pinyin
        initials = lazy_pinyin(word, style=Style.INITIALS, strict=False)
        finals = lazy_pinyin(word, style=Style.FINALS, strict=False)
    except Exception:
        return None
    if not initials or len(initials) != len(finals) or any(not v for v in finals):
        return None
    return tuple(zip(initials, finals))


def _fuzzy_syllable(initial: str, final: str) -> tuple[str, str]:
    """Normalize common Mandarin ASR/dialect confusions (zh/z, ch/c, sh/s, n/l, ang/an, eng/en, ing/in)."""
    init_map = {"zh": "z", "ch": "c", "sh": "s", "l": "n"}
    fin_map = {
        "ang": "an", "eng": "en", "ing": "in",
        "iang": "ian", "iong": "ion", "uang": "uan",
    }
    return init_map.get(initial, initial), fin_map.get(final, final)


def _fuzzy_key(syllables: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    return tuple(_fuzzy_syllable(i, f) for i, f in syllables)


def _match_candidates(base: str) -> tuple[list[str], list[str], list[str]]:
    """Return (exact_pinyin, fuzzy_pinyin, consonant_sub) target matches."""
    heard = _syllables(base)
    if heard is None:
        return [], [], []
    heard_fuzzy = _fuzzy_key(heard)
    n = len(heard)
    exact: list[str] = []
    fuzzy_mandarin: list[str] = []
    consonant_sub: list[str] = []
    for target in _all_targets():
        said = _syllables(target)
        if said is None or len(said) != n:
            continue
        if said == heard:
            exact.append(target)
            continue
        if _fuzzy_key(said) == heard_fuzzy:
            fuzzy_mandarin.append(target)
            continue
        if n < 3:
            continue
        if tuple(f for _, f in said) != tuple(f for _, f in heard):
            continue
        differences = [i for i, (a, b) in enumerate(zip(said, heard)) if a != b]
        # 3-char names tolerate one middle-syllable consonant change (preserves
        # 计算题/记事簿). 4+ char names tolerate one consonant change anywhere.
        if len(differences) == 1 and (n >= 4 or 0 < differences[0] < n - 1):
            consonant_sub.append(target)
    return exact, fuzzy_mandarin, consonant_sub


def _dedupe_canonical(targets: list[str]) -> list[str]:
    """Deduplicate synonyms that resolve to the same canonical target (e.g. 任务管理器 / 进程管理器 -> taskmgr.exe)."""
    if len(targets) <= 1:
        return targets
    try:
        from ..act import win_open
        groups: dict[str, str] = {}
        for t in targets:
            res = win_open.resolve_target(t, _allow_phonetic=False) if hasattr(win_open, "resolve_target") else None
            key = f"{res[0]}:{res[1].lower()}" if res else t
            groups.setdefault(key, t)
        return list(groups.values())
    except Exception:
        return targets


def correct_app_name(name: str) -> str:
    """Return a known app name for a clear phonetic match, else the input.

    Tier 1: exact tone-free pinyin (2+ Chinese chars, single canonical winner).
    Tier 2: Mandarin fuzzy pinyin (zh/z, ch/c, sh/s, n/l, n/ng) on 3+ chars.
    Tier 3: single consonant substitution with identical finals (middle syllable
            for 3-char names so 计算题/记事簿 stay distinct; any syllable for 4+).
    """
    raw = (name or "").strip()
    base = _SUFFIX.sub("", raw).strip()
    if not base or base in _PROTECTED or raw in _PROTECTED:
        return raw
    if not _CJK_ONLY.match(base) or len(base) < 2:
        return raw
    exact, fuzzy_mandarin, consonant_sub = _match_candidates(base)
    for bucket in (exact, fuzzy_mandarin, consonant_sub):
        if not bucket:
            continue
        unique = _dedupe_canonical(bucket)
        if len(unique) == 1:
            return unique[0]
        return raw
    return raw


def suggest_app_names(name: str, *, limit: int = 3) -> list[str]:
    """Return up to `limit` phonetic/prefix candidate names for user/VLM clarification."""
    base = _SUFFIX.sub("", (name or "").strip()).strip()
    if not base or not _CJK_ONLY.match(base) or len(base) < 2:
        return []
    exact, fuzzy_mandarin, consonant_sub = _match_candidates(base)
    ordered: list[str] = []
    seen: set[str] = set()
    for t in (*exact, *fuzzy_mandarin, *consonant_sub):
        if t not in seen:
            seen.add(t)
            ordered.append(t)
    if len(ordered) < limit:
        for t in _all_targets():
            if t in seen:
                continue
            if len(base) >= 2 and (t.startswith(base) or base.startswith(t)):
                seen.add(t)
                ordered.append(t)
            if len(ordered) >= limit:
                break
    return ordered[:limit]


def repair_spoken_command(text: str) -> str:
    """Repair only the opening app name of an explicit command, idempotently."""
    if not isinstance(text, str) or not text or len(text) > 360:
        return text
    m = _OPEN.match(text)
    if not m:
        return correct_shortcut_phrase(text)
    heard = m["name"].strip()
    corrected = correct_app_name(heard)
    if corrected == heard:
        return text
    # Replace only the name span. Preserve punctuation, the arithmetic body,
    # any dictated payload and the original request wording around it.
    return text[:m.start("name")] + corrected + text[m.end("name"):]


@lru_cache(maxsize=1)
def _shortcut_phrases() -> tuple[str, ...]:
    try:
        from ..instant import _ZH_SHORTCUTS
        return tuple(k for k in _ZH_SHORTCUTS if _CJK_ONLY.match(k) and 3 <= len(k) <= 8)
    except Exception:
        return ()


def _syllable_close(a: tuple[str, str], b: tuple[str, str]) -> bool:
    if a == b:
        return True
    fa, fb = _fuzzy_syllable(*a), _fuzzy_syllable(*b)
    if fa == fb:
        return True
    if fa[0] == fb[0] and fa[1] and fb[1] and (fa[1].startswith(fb[1]) or fb[1].startswith(fa[1]) or fa[1][0] == fb[1][0]):
        return True
    if fa[1] == fb[1] and fa[0] and fb[0]:
        return True
    return False


def correct_shortcut_phrase(text: str) -> str:
    """Repair a whole short Chinese shortcut command via fuzzy pinyin against _ZH_SHORTCUTS.

    Conservative: matches only complete utterances of 3-8 CJK chars (ignoring trailing
    punctuation), skips exact matches and protected words, and fires only on a single
    unique key-chord winner.
    """
    if not isinstance(text, str) or not text:
        return text
    stripped = text.strip()
    m = re.match(r"^(?:请|帮我|给我)?([\u3400-\u9fff]{3,8})([。.!！]?)$", stripped)
    if not m:
        return text
    body, tail = m.group(1), m.group(2)
    targets = _shortcut_phrases()
    if not targets or body in targets:
        return text
    heard = _syllables(body)
    if heard is None:
        return text
    n = len(heard)
    heard_fuzzy = _fuzzy_key(heard)
    exact: list[str] = []
    fuzzy: list[str] = []
    near: list[str] = []
    for target in targets:
        said = _syllables(target)
        if said is None or len(said) != n:
            continue
        if said == heard:
            exact.append(target)
            continue
        if _fuzzy_key(said) == heard_fuzzy:
            fuzzy.append(target)
            continue
        if n >= 4:
            diffs = sum(1 for a, b in zip(said, heard) if _fuzzy_syllable(*a) != _fuzzy_syllable(*b))
            if diffs == 1 and all(_syllable_close(a, b) for a, b in zip(said, heard)):
                near.append(target)
    from ..instant import _ZH_SHORTCUTS
    for bucket in (exact, fuzzy, near):
        if not bucket:
            continue
        if len({_ZH_SHORTCUTS.get(t) for t in bucket}) == 1:
            return bucket[0] + tail
        return text
    return text

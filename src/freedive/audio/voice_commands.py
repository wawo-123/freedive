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
    "设置", "资源管理器", "文件资源管理器", "任务管理器", "控制面板", "截图工具",
    "终端", "命令提示符", "命令提示符窗口", "剪映", "剪映专业版",
    "Edge", "Edge浏览器", "Chrome", "Chrome浏览器", "Firefox", "火狐浏览器", "bilibili",
)
_PROTECTED = frozenset(_APPS)
_TARGETS = tuple(name for name in _APPS if name not in ("计时器", "秒表", "计算机", "命令提示符窗口"))
_POLITE = r"(?:(?:请|麻烦|麻烦你|可以|能不能|帮我|给我|我要|我想)\s*)*"
_OPEN = re.compile(
    rf"^{_POLITE}(?:打开|启动|运行)\s*(?:一下|我的|这个|那个)?\s*"
    r"(?P<name>[A-Za-z\u3400-\u9fff][A-Za-z0-9_\-\u3400-\u9fff ]{1,18}?)"
    r"(?=$|[，,。.!！?？、；;\n]|\s*(?:并|然后|接着|帮我|给我|里面|里的|计算|算一下|算|输入|搜索))"
)
_SUFFIX = re.compile(r"(?:软件|程序|应用|工具)$")


@lru_cache(maxsize=128)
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


def correct_app_name(name: str) -> str:
    """Return a known app name for a clear phonetic match, else the input.

    Three-syllable-or-longer names tolerate one changed consonant in a middle
    syllable when every vowel ending agrees. This matches observed mishearings
    such as 击断器/计算器 and 纪栓器/计算器 without mapping 计时器 (timer),
    计算机 (computer), or short ordinary words. No fuzzy shortcut launches.
    """
    raw = (name or "").strip()
    base = _SUFFIX.sub("", raw).strip()
    if not base or base in _PROTECTED or raw in _TARGETS:
        return raw
    # Only Chinese names go through the phonetic matcher.
    if len(re.findall(r"[\u3400-\u9fff]", base)) != len(base) or len(base) < 3:
        return raw
    heard = _syllables(base)
    if heard is None:
        return raw
    exact: list[str] = []
    fuzzy: list[str] = []
    for target in _TARGETS:
        said = _syllables(target)
        if said is None or len(said) != len(heard) or len(said) < 3:
            continue
        if said == heard:
            exact.append(target)
            continue
        if tuple(f for _, f in said) != tuple(f for _, f in heard):
            continue
        differences = [i for i, (a, b) in enumerate(zip(said, heard)) if a != b]
        # Only a consonant substitution in one of the internal syllables.
        if len(differences) == 1 and 0 < differences[0] < len(said) - 1:
            fuzzy.append(target)
    matches = exact or (fuzzy if len(fuzzy) == 1 else [])
    if len(matches) != 1:
        return raw
    return matches[0]


def repair_spoken_command(text: str) -> str:
    """Repair only the opening app name of an explicit command, idempotently."""
    if not isinstance(text, str) or not text or len(text) > 360:
        return text
    m = _OPEN.match(text)
    if not m:
        return text
    heard = m["name"].strip()
    corrected = correct_app_name(heard)
    if corrected == heard:
        return text
    # Replace only the name span. Preserve punctuation, the arithmetic body,
    # any dictated payload and the original request wording around it.
    return text[:m.start("name")] + corrected + text[m.end("name"):]

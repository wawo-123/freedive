"""Dynamic ASR hotword builder sourced from core terms, installed Windows apps, and custom vocab."""
from __future__ import annotations

import json
import re
import sys
import threading
import time

_CORE_HOTWORDS: tuple[str, ...] = (
    "记事本", "计算器", "画图", "任务管理器", "进程管理器", "资源管理器", "控制面板",
    "设备管理器", "资源监视器", "性能监视器", "截图工具", "命令提示符", "终端", "设置",
    "微信", "B站", "豆包", "剪映", "网易云音乐", "谷歌浏览器", "火狐浏览器",
    "Edge", "Chrome", "Firefox", "VS Code", "PyCharm", "GitHub", "Steam",
    "Vivado", "Vitis", "MATLAB", "Altium", "Antigravity", "Freedive", "DeepSeek",
    "ChatGPT", "Claude", "Gemini", "Python", "PowerShell", "Everything",
)

_SKIP_SHORTCUT_RE = re.compile(
    r"uninstall|卸载|readme|help|帮助|license|manual|文档|website|主页|修复|repair|update|更新",
    re.I,
)

_LOCK = threading.Lock()
_CACHE: tuple[float, tuple[str, ...]] = (0.0, ())
_TTL_S = 60.0


def _clean_term(raw: str) -> str:
    s = " ".join((raw or "").strip().split())
    if not s or len(s) < 2 or len(s) > 28:
        return ""
    if _SKIP_SHORTCUT_RE.search(s):
        return ""
    # Drop trailing generic shortcut labels or version numbers like "App 2.1.3"
    s = re.sub(r"\s+\d+(?:\.\d+){1,3}$", "", s).strip()
    if len(s) < 2:
        return ""
    return s


def _installed_app_names() -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        from ..winapp.app_index import get_app_index
        idx = get_app_index()
        if time.monotonic() - idx._loaded > idx._ttl_s:
            idx.refresh()
        with idx._lock:
            keys = list(idx._names.keys())
        return keys
    except Exception:
        return []


def _custom_vocab_targets() -> list[str]:
    try:
        from ..winapp import vocab as custom_vocab
        entries = custom_vocab.load_vocab()
        return [str(getattr(e, "target", "")) for e in entries if getattr(e, "target", "")]
    except Exception:
        return []


def build_hotwords(*, limit: int = 120, include_installed: bool = True, force: bool = False) -> list[str]:
    """Return a deduplicated, priority-ordered hotword list (core -> custom vocab -> installed apps)."""
    global _CACHE
    now = time.monotonic()
    with _LOCK:
        if not force and include_installed and _CACHE[1] and (now - _CACHE[0] < _TTL_S):
            return list(_CACHE[1][:limit])
    seen: set[str] = set()
    out: list[str] = []

    def _add(raw: str) -> None:
        term = _clean_term(raw)
        if not term:
            return
        k = term.casefold()
        if k not in seen:
            seen.add(k)
            out.append(term)

    for w in _CORE_HOTWORDS:
        _add(w)
    for w in _custom_vocab_targets():
        _add(w)
    if include_installed:
        for w in _installed_app_names():
            _add(w)
            if len(out) >= max(limit, 180):
                break
    result = tuple(out[: max(limit, 180)])
    if include_installed:
        with _LOCK:
            _CACHE = (now, result)
    return list(result[:limit])


def whisper_hotword_prompt(base_prompt: str, *, max_extra_chars: int = 120) -> str:
    """Append high-priority installed/custom hotwords not already in `base_prompt`."""
    base = (base_prompt or "").strip()
    base_low = base.casefold()
    extras: list[str] = []
    used = 0
    for term in build_hotwords(limit=120):
        if term.casefold() in base_low:
            continue
        add_len = len(term) + 1
        if used + add_len > max_extra_chars:
            break
        extras.append(term)
        used += add_len
    if not extras:
        return base
    sep = "" if (not base or base.endswith(("。", "、", "，", " "))) else "、"
    return f"{base}{sep}{'、'.join(extras)}。"


def doubao_hotword_context(*, limit: int = 60) -> str:
    """Build compact Volcengine Seed-ASR `corpus.context` JSON string."""
    words = build_hotwords(limit=limit)
    if not words:
        return ""
    return json.dumps({"hotwords": [{"word": w} for w in words]}, ensure_ascii=False)

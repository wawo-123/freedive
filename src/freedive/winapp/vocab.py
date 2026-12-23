"""User-defined spoken vocabulary and accent aliases (%APPDATA%\\Freefall\\custom_vocab.json)."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re

from .secrets import app_data_dir

VOCAB_FILE = "custom_vocab.json"

TARGET_PRESETS: tuple[tuple[str, str], ...] = (
    ("Edge 浏览器", "Edge"),
    ("Chrome 浏览器", "Chrome"),
    ("Firefox 浏览器", "Firefox"),
    ("浏览器（默认）", "浏览器"),
    ("Bilibili (B站)", "bilibili"),
    ("记事本", "记事本"),
    ("画图", "画图"),
    ("计算器", "计算器"),
    ("资源管理器", "资源管理器"),
    ("任务管理器", "任务管理器"),
    ("设置", "设置"),
    ("剪映", "剪映"),
    ("DeepSeek Harness", "DeepSeek Harness"),
    ("ChatGPT", "ChatGPT"),
    ("Antigravity", "Antigravity"),
)


@dataclass
class VocabEntry:
    spoken: str
    target: str
    enabled: bool = True


def vocab_path() -> Path:
    return app_data_dir() / VOCAB_FILE


def load_vocab(path: Path | None = None) -> list[VocabEntry]:
    target_path = path or vocab_path()
    if not target_path.is_file():
        return []
    try:
        raw = json.loads(target_path.read_text(encoding="utf-8"))
    except Exception:
        return []
    out: list[VocabEntry] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            sk, tv = str(k).strip(), str(v).strip()
            if sk and tv:
                out.append(VocabEntry(spoken=sk, target=tv, enabled=True))
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            sk = str(item.get("spoken", "")).strip()
            tv = str(item.get("target", "")).strip()
            if sk and tv:
                out.append(VocabEntry(spoken=sk, target=tv, enabled=bool(item.get("enabled", True))))
    return out


def save_vocab(entries: list[VocabEntry], path: Path | None = None) -> None:
    target_path = path or vocab_path()
    clean = [
        asdict(VocabEntry(spoken=e.spoken.strip(), target=e.target.strip(), enabled=bool(e.enabled)))
        for e in entries
        if e.spoken.strip() and e.target.strip()
    ]
    tmp = target_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target_path)


def upsert_entry(entries: list[VocabEntry], spoken: str, target: str) -> list[VocabEntry]:
    sp = spoken.strip()
    tg = target.strip()
    if not sp or not tg:
        return list(entries)
    out: list[VocabEntry] = []
    replaced = False
    for e in entries:
        if e.spoken.strip().casefold() == sp.casefold():
            out.append(VocabEntry(spoken=sp, target=tg, enabled=True))
            replaced = True
        else:
            out.append(e)
    if not replaced:
        out.append(VocabEntry(spoken=sp, target=tg, enabled=True))
    return out


def apply_vocab(text: str, entries: list[VocabEntry] | None = None) -> tuple[str, list[tuple[str, str]]]:
    """Single-pass longest-match-first substitution (never chains or loops)."""
    if not isinstance(text, str) or not text:
        return text, []
    active = [
        e for e in (load_vocab() if entries is None else entries)
        if e.enabled and e.spoken.strip() and e.target.strip()
    ]
    if not active:
        return text, []
    # Longest spoken phrase first so specific rules beat shorter substrings.
    active.sort(key=lambda e: len(e.spoken.strip()), reverse=True)
    lookup: dict[str, VocabEntry] = {}
    patterns: list[str] = []
    for e in active:
        key = e.spoken.strip().casefold()
        if key not in lookup:
            lookup[key] = e
            patterns.append(re.escape(e.spoken.strip()))
    if not patterns:
        return text, []
    rx = re.compile("|".join(patterns), re.IGNORECASE)
    applied: list[tuple[str, str]] = []

    def _sub(match: re.Match[str]) -> str:
        orig = match.group(0)
        entry = lookup.get(orig.casefold())
        if entry is None:
            return orig
        applied.append((orig, entry.target))
        return entry.target

    result = rx.sub(_sub, text)
    return result, applied


_LEARN_VOCAB_RE = re.compile(
    r"^(?:请帮我|帮我|请)?(?:记住|以后|下次)[，,\s]*把\s*[「“\"']?([^「」“”\"'，,。！？!\n]{1,24}?)[」”\"']?\s*"
    r"(?:改成|换成|识别成|纠正为|纠正成|映射成|对应成|当作)\s*[「“\"']?([^「」“”\"'，,。！？!\n]{1,32}?)[」”\"']?[。！!]?$",
    re.I,
)


def parse_learn_command(text: str) -> tuple[str, str] | None:
    """Parse spoken teaching phrases like '记住把自算器改成计算器'."""
    if not isinstance(text, str):
        return None
    m = _LEARN_VOCAB_RE.match(text.strip())
    if not m:
        return None
    sp, tg = m.group(1).strip(), m.group(2).strip()
    if not sp or not tg or sp.casefold() == tg.casefold():
        return None
    return sp, tg


def learn_vocab_entry(text: str, path: Path | None = None) -> tuple[str, str] | None:
    """If text is a voice-teaching command, persist it to custom_vocab.json and return (spoken, target)."""
    pair = parse_learn_command(text)
    if pair is None:
        return None
    sp, tg = pair
    entries = load_vocab(path)
    save_vocab(upsert_entry(entries, sp, tg), path)
    return sp, tg

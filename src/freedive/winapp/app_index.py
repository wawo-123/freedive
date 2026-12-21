"""Resolve app names against installed shortcuts with aliases and a margin.

The index is only a source of candidate names. `open_target` remains the only
component allowed to launch a program. A close match is returned as an error
for clarification, never guessed.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import threading
import time
import unicodedata


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold()
    return "".join(ch for ch in text if ch.isalnum())


def _bigrams(value: str) -> set[str]:
    return {value[i:i + 2] for i in range(len(value) - 1)} if len(value) > 1 else {value}


def _similarity(query: str, target: str) -> float:
    if not query or not target:
        return 0.0
    if query == target:
        return 1.0
    a, b = _bigrams(query), _bigrams(target)
    dice = 2 * len(a & b) / max(1, len(a) + len(b))
    # For very short Chinese menu names, a single shared bigram is a useful
    # hint (“记事” → “记事本”), never enough to launch.
    overlap = len(a & b) / max(1, min(len(a), len(b)))
    # A one-character spelling error is common in ASR but should not override
    # an exact or distinct name. Prefix matches are useful for menu folders.
    shortest = min(len(query), len(target))
    prefix = shortest >= 2 and (target.startswith(query) or query.startswith(target))
    return max(dice, 0.8 * overlap if prefix else 0.0)


@dataclass(frozen=True)
class AppMatch:
    name: str
    target: str
    score: float
    second: float
    kind: str

    @property
    def ambiguous(self) -> bool:
        return self.second >= 0.64 and self.score - self.second < 0.14


def _roots() -> list[Path]:
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft/Windows/Start Menu/Programs",
    ]
    # Portable installs commonly keep their shortcuts on the desktop.
    roots.append(Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop")
    roots.append(Path.home() / "Desktop")
    return roots


class AppIndex:
    def __init__(self, *, roots=None, aliases_path: Path | None = None, ttl_s: float = 20.0):
        self._roots = list(roots) if roots is not None else _roots()
        self._aliases_path = aliases_path
        self._ttl_s = ttl_s
        self._lock = threading.RLock()
        self._names: dict[str, str] = {}
        # (folded alias, shortcut key). The shortcut key indexes _names.
        self._aliases: list[tuple[str, str]] = []
        self._loaded = float("-inf")

    def _load_aliases(self) -> None:
        if self._aliases_path is None:
            return
        try:
            data = json.loads(Path(self._aliases_path).read_text(encoding="utf-8"))
            lookup = {}
            for key in self._names:
                lookup.setdefault(_fold(key), []).append(key)
            if isinstance(data, dict):
                for name, values in data.items():
                    if isinstance(name, str) and isinstance(values, list) and all(isinstance(v, str) for v in values):
                        for key in lookup.get(_fold(name), []):
                            self._aliases.extend((_fold(alias), key) for alias in values[:20] if _fold(alias))
        except (OSError, ValueError, TypeError):
            pass

    def refresh(self) -> None:
        names: dict[str, str] = {}
        for root in self._roots:
            try:
                if not Path(root).is_dir():
                    continue
                files = Path(root).glob if Path(root).name.casefold() == "desktop" else Path(root).rglob
                for path in files("*.lnk"):
                    key = path.stem.casefold()
                    if key.startswith(("uninstall", "卸载")):
                        continue
                    names.setdefault(key, str(path))
            except (OSError, RuntimeError):
                continue
        with self._lock:
            self._names = names
            self._loaded = time.monotonic()
            self._aliases.clear()
            self._load_aliases()

    def resolve(self, query: str) -> AppMatch | None:
        q = _fold(query)
        if not q:
            return None
        with self._lock:
            if time.monotonic() - self._loaded > self._ttl_s:
                self.refresh()
            names = self._names
            terms = [(name, name) for name in names]
            terms.extend((alias, key) for alias, key in self._aliases)
        best: dict[str, tuple[float, str]] = {}
        for term, name in terms:
            folded = _fold(term)
            score = 1.0 if folded == q else _similarity(q, folded)
            if folded == q and term == name and name in names:
                kind = "exact"
            else:
                kind = "alias" if folded == q else "similar"
            if score >= 0.64 and (name not in best or score > best[name][0]):
                best[name] = score, kind
        if not best:
            return None
        ranked = sorted(best, key=lambda name: best[name][0], reverse=True)
        name = ranked[0]
        score, kind = best[name]
        second = best[ranked[1]][0] if len(ranked) > 1 else 0.0
        if score < 0.78:
            return None
        return AppMatch(Path(names[name]).stem, names[name], score, second, kind)


_index: AppIndex | None = None
_index_lock = threading.Lock()


def get_app_index() -> AppIndex:
    global _index
    with _index_lock:
        if _index is None:
            from .secrets import app_data_dir
            _index = AppIndex(aliases_path=app_data_dir() / "app_aliases.json")
        return _index

"""The monorepo migration (scripts/migrate_monorepo.py) still fits the tree:
every move has its source and a free destination, and every path edit finds
its file and its text. A failure here means a change touched a path the
migration rewrites: update the script's MOVES or EDITS with it."""

import importlib.util
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "migrate_monorepo.py"


def load():
    assert SCRIPT.is_file(), f"Missing migration checker: {SCRIPT}"
    spec = importlib.util.spec_from_file_location("migrate_monorepo", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.MOVES and mod.EDITS, "The migration needs real moves and path edits"
    return mod


def before_move(mod, rel: str) -> str:
    for src, dst in mod.MOVES:
        if rel.startswith(dst + "/"):
            return src + rel[len(dst):]
    return rel


def test_moves_are_possible():
    mod = load()
    assert mod.plan_problems(ROOT) == []


def test_every_edit_finds_its_file_and_text():
    mod = load()
    missing = []
    for rel, old, new in mod.EDITS:
        p = ROOT / before_move(mod, rel)
        if not p.is_file():
            missing.append(f"{rel}: no file")
        elif old not in p.read_text(encoding="utf-8"):
            missing.append(f"{rel}: {old!r}")
        assert old != new, rel
    assert not missing, missing


def test_migration_rehearsal(tmp_path):
    """Rehearse the planned moves and rewrites using only disposable copies."""
    mod = load()
    for src, _ in mod.MOVES:
        shutil.copytree(ROOT / src, tmp_path / src)
    for rel, _, _ in mod.EDITS:
        path = before_move(mod, rel)
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, tmp_path / path)
    assert not mod.plan_problems(tmp_path)
    for src, dst in mod.MOVES:
        target = tmp_path / dst
        target.parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / src).rename(target)
    for rel, old, new in mod.EDITS:
        path = tmp_path / rel
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new), encoding="utf-8")
    assert (tmp_path / "clients/macos/Sources/FreediveCore/Protocol.swift").is_file()
    for path in tmp_path.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "app/build" not in text and "app/scripts/" not in text
        compile(text, str(path), "exec")
    problems = mod.plan_problems(tmp_path)
    assert any("Missing source" in p for p in problems)
    assert any("Destination already exists" in p for p in problems)
    assert any("Unexpected path" in p for p in problems)

"""Check the app/ -> clients/macos/ migration for the Windows distribution.

The CLI only checks the plan. Tests rehearse the changes in a temporary tree.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOVES = (("app", "clients/macos"),)
# Relative paths use the post-migration layout. The Python package remains in src.
EDITS = (
    ("src/freedive/bench_live.py", "app/build/", "clients/macos/build/"),
    ("src/freedive/bench_live.py", "app/scripts/bundle.sh", "clients/macos/scripts/bundle.sh"),
    ("src/freedive/cli.py", "app/build/", "clients/macos/build/"),
    ("tests/test_bench_live.py", "app/build", "clients/macos/build"),
)


def plan_problems(root: Path) -> list[str]:
    """Report missing inputs and blocking paths without modifying the checkout."""
    problems = []
    for source, destination in MOVES:
        src, dst = root / source, root / destination
        if not src.is_dir():
            problems.append(f"Missing source directory {source}")
        if dst.exists() or dst.is_symlink():
            problems.append(f"Destination already exists {destination}")
        if dst.parent.exists() and not dst.parent.is_dir():
            problems.append(f"Destination parent is not a directory {dst.parent}")
        if not dst.resolve().is_relative_to(root.resolve()):
            problems.append(f"Destination outside repository {destination}")
    for relative, old, new in EDITS:
        path = root / relative
        if not path.is_file():
            problems.append(f"Missing file {relative}")
            continue
        text = path.read_text(encoding="utf-8")
        if old not in text or new in text:
            problems.append(f"Unexpected path references in {relative} for {old}")
    return problems


def main() -> int:
    problems = plan_problems(ROOT)
    if problems:
        print(*problems, sep="\n")
        return 1
    for src, dst in MOVES:
        print(f"{src} -> {dst}")
    for file, old, new in EDITS:
        print(f"{file}  {old} -> {new}")
    print("Migration plan verified. No files changed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

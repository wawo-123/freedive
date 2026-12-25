"""Permanent pytest wrapper for the 150-case 5-app stress suite."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "five_app_stress.py"
_SPEC = importlib.util.spec_from_file_location("five_app_stress", _SCRIPT)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules["five_app_stress"] = _MOD
_SPEC.loader.exec_module(_MOD)


def test_five_app_150_all_pass():
    passed, total, _stats, failures = _MOD.run_suite()
    assert not failures, "\n".join(failures)
    assert passed == total == 150


def test_line_parser_buffers_multiline_say():
    from freedive.commands import Command, LineParser, Rejected
    p = LineParser(width=960, height=540)
    raw = 'say "Git 区别：\n\n1. merge 保留分支\n2. rebase 线性历史"\ndone "ok"\n'
    out = p.feed(raw) + p.flush()
    cmds = [x for x in out if isinstance(x, Command)]
    rejs = [x for x in out if isinstance(x, Rejected)]
    assert not rejs
    assert [c.verb for c in cmds] == ["say", "done"]
    assert "merge 保留分支" in cmds[0].args["text"]
    assert "rebase 线性历史" in cmds[0].args["text"]

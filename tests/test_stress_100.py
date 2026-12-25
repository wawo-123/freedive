"""Permanent pytest wrapper for the 100-round adversarial verification harness."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stress_100.py"
_SPEC = importlib.util.spec_from_file_location("stress_100", _SCRIPT)
assert _SPEC and _SPEC.loader
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules["stress_100"] = _MOD
_SPEC.loader.exec_module(_MOD)


def test_stress_100_all_adversarial_checks_pass():
    passed, total, failures = _MOD.run_all()
    assert not failures, "\n".join(failures)
    assert passed == total == 100

"""~/.freefall holds the brain's control socket, so it must stay private (0700)."""

import sys
import pytest

WINDOWS = sys.platform == "win32"


def set_access(path, permissions):
    if not WINDOWS:
        path.chmod(permissions)
        return
    import win32security as sec
    from freefall.win_acl import protect
    protect(path)
    acl = sec.GetNamedSecurityInfo(str(path), 1, sec.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
    # Users / Everyone get the group / world access in the Unix fixture.
    for sid, bits in [("S-1-5-32-545", permissions >> 3), ("S-1-1-0", permissions)]:
        acl.AddAccessAllowedAce(sec.ACL_REVISION, 3 if bits & 2 else 1, sec.ConvertStringSidToSid(sid))
    sec.SetNamedSecurityInfo(str(path), 1, sec.DACL_SECURITY_INFORMATION, None, None, acl, None)


def private(path):
    if WINDOWS:
        from freefall.win_acl import trusted
        return trusted(path, private=True)
    return mode(path) == 0o700

from freefall.server import socket_path
from freefall.tasks import TaskStore


def mode(path):
    return path.stat().st_mode & 0o777


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def test_task_store_creates_a_private_data_dir(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    assert private(home / ".freefall")


def test_cli_then_brain_works_on_a_fresh_home(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    assert socket_path(8765) == home / ".freefall" / ("control-8765.json" if WINDOWS else "control-8765.sock")


def test_brain_tightens_a_dir_others_could_only_read(home):
    (home / ".freefall").mkdir(mode=0o755)
    set_access(home / ".freefall", 0o755)
    socket_path(8765)
    assert private(home / ".freefall")


@pytest.mark.parametrize("unsafe", [0o775, 0o777, 0o757])
def test_brain_still_refuses_a_dir_others_could_write(home, unsafe):
    (home / ".freefall").mkdir()
    set_access(home / ".freefall", unsafe)
    with pytest.raises(PermissionError):
        socket_path(8765)
    if WINDOWS:
        from freefall.win_acl import trusted
        assert not trusted(home / ".freefall")
    else:
        assert mode(home / ".freefall") == unsafe

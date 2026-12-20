"""Windows ACL checks for private Freefall data and trusted executables."""
from pathlib import Path

import win32api
import win32con
import win32security as sec
import pywintypes

_INFO = sec.OWNER_SECURITY_INFORMATION | sec.DACL_SECURITY_INFORMATION
_TRUSTED = {
    "S-1-5-18", "S-1-5-32-544",  # LocalSystem, administrators
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",  # TrustedInstaller
}
_WRITE = 0x500D0156  # generic write/all, delete, change ACL/owner, write/append/delete-child
_ALLOW = {0, 5, 9, 11}  # standard, object and callback allow ACEs


def user_sid():
    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
    try:
        return sec.GetTokenInformation(token, sec.TokenUser)[0]
    finally:
        token.Close()


def trusted(path: Path, *, private: bool = False) -> bool:
    """Fail closed for missing ACLs, unknown owners and foreign write grants."""
    try:
        sd = sec.GetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, _INFO)
        allowed = _TRUSTED | {sec.ConvertSidToStringSid(user_sid())}
        if sec.ConvertSidToStringSid(sd.GetSecurityDescriptorOwner()) not in allowed:
            return False
        acl = sd.GetSecurityDescriptorDacl()
        if acl is None:
            return False
        for index in range(acl.GetAceCount()):
            ace = acl.GetAce(index)
            kind, flags = ace[0]
            if kind not in _ALLOW or flags & 8:  # inherit-only
                continue
            if (private or ace[1] & _WRITE) and sec.ConvertSidToStringSid(ace[-1]) not in allowed:
                return False
        return True
    except (pywintypes.error, ValueError, TypeError, OSError):
        return False


def protect(path: Path) -> None:
    """Set a protected DACL on a Freefall-owned file or directory."""
    acl = sec.ACL()
    for sid in (user_sid(), sec.ConvertStringSidToSid("S-1-5-18"), sec.ConvertStringSidToSid("S-1-5-32-544")):
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3 if path.is_dir() else 0, 0x1F01FF, sid)
    sec.SetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT,
                             sec.DACL_SECURITY_INFORMATION | sec.PROTECTED_DACL_SECURITY_INFORMATION,
                             None, None, acl, None)


def private_dir(path: Path, *, control: bool = False) -> None:
    try:
        path.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        if not path.is_dir():
            raise
        if not control:
            return
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or not trusted(path):
            raise PermissionError("Freefall control directory is not trusted")
        if trusted(path, private=True):
            return
    protect(path)

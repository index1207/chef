"""Inspect the Windows file owner and discretionary ACL without changing either."""

import ctypes
from ctypes import wintypes


class ACLSize(ctypes.Structure):
    _fields_ = [("count", wintypes.DWORD), ("used", wintypes.DWORD), ("free", wintypes.DWORD)]


class AccessACE(ctypes.Structure):
    _fields_ = [("kind", wintypes.BYTE), ("flags", wintypes.BYTE), ("size", wintypes.WORD),
                ("mask", wintypes.DWORD), ("sid_start", wintypes.DWORD)]


PVOID = ctypes.c_void_p
PPVOID = ctypes.POINTER(PVOID)
PDWORD = ctypes.POINTER(wintypes.DWORD)


def api(library, name, argtypes, restype=wintypes.BOOL):
    function = getattr(library, name)
    function.argtypes = argtypes
    function.restype = restype
    return function


class Security:
    def __init__(self):
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._get_security = api(advapi, "GetNamedSecurityInfoW", [wintypes.LPWSTR, wintypes.DWORD,
                                 wintypes.DWORD, PPVOID, PPVOID, PPVOID, PPVOID, PPVOID], wintypes.DWORD)
        self._acl_info = api(advapi, "GetAclInformation", [PVOID, PVOID, wintypes.DWORD, wintypes.DWORD])
        self._get_ace = api(advapi, "GetAce", [PVOID, wintypes.DWORD, PPVOID])
        self._convert_sid = api(advapi, "ConvertSidToStringSidW", [PVOID, PPVOID])
        self._open_token = api(advapi, "OpenProcessToken", [wintypes.HANDLE, wintypes.DWORD, PPVOID])
        self._token_info = api(advapi, "GetTokenInformation", [wintypes.HANDLE, wintypes.DWORD, PVOID,
                               wintypes.DWORD, PDWORD])
        self._current_process = api(kernel, "GetCurrentProcess", [], wintypes.HANDLE)
        self._close = api(kernel, "CloseHandle", [wintypes.HANDLE])
        self._free = api(kernel, "LocalFree", [PVOID], PVOID)
        self._drive_type = api(kernel, "GetDriveTypeW", [wintypes.LPCWSTR], wintypes.UINT)

    def _sid(self, value):
        result = PVOID()
        if not self._convert_sid(value, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.wstring_at(result)
        finally:
            self._free(result)

    def caller(self):
        token = PVOID()
        if not self._open_token(self._current_process(), 0x8, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            size = wintypes.DWORD()
            self._token_info(token, 1, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not self._token_info(token, 1, buffer, size, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            return self._sid(PVOID.from_buffer(buffer).value)
        finally:
            self._close(token)

    def acl(self, path):
        if self._drive_type(path.anchor) != 3:  # DRIVE_FIXED
            raise OSError("verification evidence requires a local fixed drive")
        owner, acl, descriptor = PVOID(), PVOID(), PVOID()
        status = self._get_security(str(path), 1, 0x5, ctypes.byref(owner), None,
                                    ctypes.byref(acl), None, ctypes.byref(descriptor))
        if status:
            raise ctypes.WinError(status)
        try:
            if not acl or not owner:
                raise OSError("verification storage must have an owner and a discretionary ACL")
            size = ACLSize()
            if not self._acl_info(acl, ctypes.byref(size), ctypes.sizeof(size), 2):
                raise ctypes.WinError(ctypes.get_last_error())
            rules = []
            for index in range(size.count):
                value = PVOID()
                if not self._get_ace(acl, index, ctypes.byref(value)):
                    raise ctypes.WinError(ctypes.get_last_error())
                ace = AccessACE.from_address(value.value)
                if ace.kind not in (0, 1):
                    raise OSError("unsupported verification storage ACL entry")
                if ace.kind == 0:  # ACCESS_ALLOWED_ACE
                    rules.append((self._sid(value.value + AccessACE.sid_start.offset), ace.mask, ace.flags))
            return self._sid(owner), rules
        finally:
            self._free(descriptor)

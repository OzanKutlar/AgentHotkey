"""Win32 signatures and a thread-owned message-only clipboard window."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager


def configure():
    user, kernel = c.windll.user32, c.windll.kernel32
    ptr, hwnd, uint, boolean = c.c_void_p, w.HWND, w.UINT, w.BOOL

    def bind(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.argtypes = args
        fn.restype = result

    bind(kernel, "GlobalAlloc", ptr, uint, c.c_size_t)
    bind(kernel, "GlobalLock", ptr, ptr)
    bind(kernel, "GlobalUnlock", boolean, ptr)
    bind(kernel, "GlobalFree", ptr, ptr)
    bind(kernel, "OpenProcess", ptr, w.DWORD, boolean, w.DWORD)
    bind(kernel, "QueryFullProcessImageNameW", boolean, ptr, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
    bind(kernel, "CloseHandle", boolean, ptr)
    bind(user, "GetClipboardData", ptr, uint)
    bind(user, "SetClipboardData", ptr, uint, ptr)
    bind(user, "OpenClipboard", boolean, hwnd)
    bind(user, "CreateWindowExW", hwnd, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
         c.c_int, c.c_int, c.c_int, c.c_int, hwnd, ptr, ptr, ptr)
    bind(user, "DestroyWindow", boolean, hwnd)
    bind(user, "GetForegroundWindow", hwnd)
    bind(user, "GetAncestor", hwnd, hwnd, uint)
    bind(user, "WindowFromPoint", hwnd, w.POINT)
    for name in ("IsWindow", "IsWindowVisible", "IsIconic", "IsZoomed"):
        bind(user, name, boolean, hwnd)
    bind(user, "GetWindowThreadProcessId", w.DWORD, hwnd, c.POINTER(w.DWORD))
    bind(user, "GetClassNameW", c.c_int, hwnd, w.LPWSTR, c.c_int)


@contextmanager
def clipboard_owner():
    user = c.windll.user32
    owner = user.CreateWindowExW(0, "STATIC", "AgentHotkey", 0, 0, 0, 0, 0, -3, None, None, None)
    if not owner:
        raise RuntimeError("Could not create clipboard owner")
    try:
        if not user.OpenClipboard(owner):
            raise RuntimeError("Clipboard busy")
        try:
            yield user
        finally:
            user.CloseClipboard()
    finally:
        user.DestroyWindow(owner)

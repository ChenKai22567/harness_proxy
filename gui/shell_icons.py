"""Load the exact multi-resolution ICO frame for a Windows shell surface."""
import ctypes
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                              ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = wintypes.HANDLE
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.SendMessageW.restype = wintypes.LPARAM
user32.DestroyIcon.argtypes = [wintypes.HICON]
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND


def icon_size(hwnd, small):
    metric = 49 if small else 11  # SM_CXSMICON / SM_CXICON
    if hwnd and hasattr(user32, "GetDpiForWindow") and hasattr(user32, "GetSystemMetricsForDpi"):
        dpi = user32.GetDpiForWindow(wintypes.HWND(hwnd))
        if dpi:
            return user32.GetSystemMetricsForDpi(metric, dpi)
    return user32.GetSystemMetrics(metric)


def load_icon(path, size):
    return user32.LoadImageW(None, str(path), 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE


class WindowIcons:
    def __init__(self, path):
        self.path = path
        self._handle = None
        self._target = None

    def apply(self, child_hwnd):
        hwnd = user32.GetParent(child_hwnd)
        if not hwnd:
            return
        size = icon_size(hwnd, small=False)
        if self._target != (hwnd, size):
            handle = load_icon(self.path, size)
            if handle:
                user32.SendMessageW(hwnd, 0x80, 1, handle)  # ICON_BIG for the shell
                # Assigning ICON_BIG can regenerate Explorer's small fallback.
                # Clear it afterwards so DWM keeps the caption empty.
                user32.SendMessageW(hwnd, 0x80, 0, 0)
                self.close()
                self._handle = handle
                self._target = (hwnd, size)

    def close(self):
        # Tk owns its original icon. Release only the handle loaded here.
        if self._handle:
            user32.DestroyIcon(self._handle)
        self._handle = self._target = None

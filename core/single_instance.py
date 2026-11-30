"""One launcher and one wake-up event per Windows session and user data directory."""
import ctypes
import hashlib
import os
import threading
import time
from ctypes import wintypes


def _namespace():
    directory = os.path.normcase(os.path.abspath(os.environ["LOCALAPPDATA"]))
    key = hashlib.sha256(directory.encode("utf-8")).hexdigest()[:24]
    return "Local\\HarnessProxyLauncher." + key


def _api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, argtypes, restype in (
        ("CreateMutexW", [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        ("CreateEventW", [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        ("OpenEventW", [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
        ("WaitForSingleObject", [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
        ("SetEvent", [wintypes.HANDLE], wintypes.BOOL),
        ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
    ):
        fn = getattr(api, name)
        fn.argtypes = argtypes
        fn.restype = restype
    return api


class SingleInstanceGuard:
    def __init__(self, mutex_name=None):
        self._name = mutex_name or _namespace()
        self._api = _api()
        self._handle = None
        self._event = None

    def acquire(self):
        ctypes.set_last_error(0)
        handle = self._api.CreateMutexW(None, False, self._name)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:
            self._api.CloseHandle(handle)
            return False
        self._handle = handle
        # Create before loading Tk so a double click during startup is retained.
        self._event = self._api.CreateEventW(None, False, False, self._name + ".Show")
        if not self._event:
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())
        return True

    def close(self):
        for handle in (self._event, self._handle):
            if handle:
                self._api.CloseHandle(handle)
        self._handle = self._event = None


def notify_existing_instance(attempts=8):
    api = _api()
    for _ in range(attempts):
        handle = api.OpenEventW(2, False, _namespace() + ".Show")
        if handle:
            try:
                return bool(api.SetEvent(handle))
            finally:
                api.CloseHandle(handle)
        time.sleep(0.05)
    return False


def start_wakeup_server(is_running, on_wakeup, on_bind_failed=None):
    def listen():
        api = _api()
        handle = api.OpenEventW(0x100000, False, _namespace() + ".Show")
        if not handle:
            if on_bind_failed:
                on_bind_failed("无法打开本用户的窗口唤醒事件。")
            return
        try:
            while is_running():
                result = api.WaitForSingleObject(handle, 1000)
                if result == 0:
                    on_wakeup()
                elif result != 258:  # WAIT_TIMEOUT
                    break
        finally:
            api.CloseHandle(handle)
    threading.Thread(target=listen, daemon=True, name="single-instance-wakeup").start()

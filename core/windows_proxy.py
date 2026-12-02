"""Read and change the interactive user's default WinINet connection."""
import ctypes as ct
from ctypes import wintypes as w
from dataclasses import dataclass
import winreg


@dataclass(frozen=True)
class ProxySettings:
    flags: int
    server: str
    bypass: str
    pac: str

    @property
    def configured(self):
        return bool(self.flags & (2 | 4))


class _Value(ct.Union):
    _fields_ = [("number", w.DWORD), ("string", ct.c_void_p), ("time", w.FILETIME)]


class _Option(ct.Structure):
    _fields_ = [("code", w.DWORD), ("value", _Value)]


class _Options(ct.Structure):
    _fields_ = [("size", w.DWORD), ("connection", w.LPWSTR), ("count", w.DWORD),
                ("error", w.DWORD), ("options", ct.POINTER(_Option))]


class WindowsProxy:
    connection = None  # NULL selects the current user's default LAN connection.

    def __init__(self):
        api = ct.WinDLL("wininet", use_last_error=True)
        self.query = api.InternetQueryOptionW
        self.query.argtypes = [w.HANDLE, w.DWORD, ct.c_void_p, ct.POINTER(w.DWORD)]
        self.set = api.InternetSetOptionW
        self.set.argtypes = [w.HANDLE, w.DWORD, ct.c_void_p, w.DWORD]
        self.free = ct.WinDLL("kernel32").GlobalFree
        self.free.argtypes = [w.HANDLE]
        self.free.restype = w.HANDLE

    def _options(self, flags_code):
        array = (_Option * 4)()
        for option, code in zip(array, (flags_code, 2, 3, 4)):
            option.code = code
        return _Options(ct.sizeof(_Options), self.connection, len(array), 0, array)

    def read(self):
        options = self._options(10)  # INTERNET_PER_CONN_FLAGS_UI includes auto-detect.
        size = w.DWORD(options.size)
        try:
            if not self.query(None, 75, ct.byref(options), ct.byref(size)):
                raise ct.WinError(ct.get_last_error())
            values = [options.options[i].value.string for i in (1, 2, 3)]
            return ProxySettings(options.options[0].value.number,
                                 *(ct.wstring_at(ptr) if ptr else "" for ptr in values))
        finally:
            for i in (1, 2, 3):
                ptr = options.options[i].value.string
                if ptr:
                    self.free(ptr)

    @staticmethod
    def check_policy():
        path = r"Software\Policies\Microsoft\Windows\CurrentVersion\Internet Settings"
        restrictions = [(winreg.HKEY_LOCAL_MACHINE, path, "ProxySettingsPerUser", 0)]
        control = r"Software\Policies\Microsoft\Internet Explorer\Control Panel"
        restrictions.extend((root, control, "Proxy", 1) for root in
                            (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE))
        for root, key, name, restricted in restrictions:
            try:
                with winreg.OpenKey(root, key) as handle:
                    if winreg.QueryValueEx(handle, name)[0] == restricted:
                        raise PermissionError("Windows 策略限制更改当前用户的系统代理。")
            except FileNotFoundError:
                pass

    def write(self, settings):
        self.check_policy()
        options = self._options(1)  # Writes always use INTERNET_PER_CONN_FLAGS.
        options.options[0].value.number = settings.flags
        buffers = [ct.create_unicode_buffer(s) for s in (settings.server, settings.bypass, settings.pac)]
        for i, buf in enumerate(buffers, 1):
            options.options[i].value.string = ct.cast(buf, ct.c_void_p)
        if not self.set(None, 75, ct.byref(options), options.size):
            raise ct.WinError(ct.get_last_error())
        for code in (95, 37):  # PROXY_SETTINGS_CHANGED, REFRESH
            if not self.set(None, code, None, 0):
                raise ct.WinError(ct.get_last_error())

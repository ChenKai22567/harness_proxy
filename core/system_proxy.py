"""Own a temporary Windows proxy setting and recover it after the owner exits."""
from contextlib import contextmanager
from dataclasses import asdict, replace
import json
import msvcrt
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import uuid

import psutil

from core.config_manager import ConfigManager
from core.embedded_proxy import atomic_json
from core.proxy_profiles import ProxyError
from core.traffic_meter import MeteredListener
from core.windows_proxy import ProxySettings, WindowsProxy


class ConfirmTakeover(Exception):
    def __init__(self, current):
        self.current = current


def _without_legacy_test_settings(settings):
    """Remove only the fingerprints written by the retired WinINet fixture."""
    flags, server, pac = settings.flags, settings.server, settings.pac
    if re.fullmatch(r"[0-9a-f]{32}\.invalid:32497", server, re.IGNORECASE):
        server = ""
        flags &= ~2
    if pac == "https://example.invalid/test.pac":
        pac = ""
        flags &= ~4
    if server == settings.server and pac == settings.pac:
        return settings
    return replace(settings, flags=flags or 1, server=server, pac=pac)


def _alive(identity):
    try:
        return psutil.Process(identity[0]).create_time() == identity[1]
    except psutil.NoSuchProcess:
        return False


def _matching_target(record, current):
    for target in reversed(record["targets"]):
        expected = ProxySettings(**target["settings"])
        if current.flags & 2 and current.server == expected.server:
            return target
    return None


class SystemProxy:
    def __init__(self, directory=None, windows=None):
        self.directory = Path(directory or Path(os.environ["LOCALAPPDATA"]) / "HarnessProxyLauncher")
        self.path = self.directory / "system-proxy.json"
        self.windows = windows or WindowsProxy()
        self.owner = [os.getpid(), psutil.Process().create_time()]
        self.listener = None

    def _close_listener(self):
        if self.listener:
            self.listener.close()
            self.listener = None

    @contextmanager
    def _lock(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "system-proxy.lock").open("a+b") as file:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)

    def _record(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def _write(self, settings):
        self.windows.write(settings)
        if self.windows.read() != settings:
            raise ProxyError("Windows 未应用代理设置，请检查系统策略后重试。")

    def _restore(self, record, previous=None):
        current = self.windows.read()
        target = _matching_target(record, current)
        if not target and "before" in record:
            # A native write can fail between fields. Only roll back a mixture
            # of the two known states, never an unrelated address or policy.
            before = ProxySettings(**record["before"])
            intended = ProxySettings(**record["targets"][-1]["settings"])
            if current != before and all(getattr(current, key) in (getattr(before, key), getattr(intended, key))
                                         for key in vars(before)):
                restored = _without_legacy_test_settings(ProxySettings(**(previous or record["original"])))
                self._write(restored)
                return restored
        if target:
            applied = ProxySettings(**target["settings"])
            original = ProxySettings(**(previous or record["original"]))
            changed_flags = current.flags ^ applied.flags
            # Keep bypass/PAC edits made by another client during our session.
            restored = replace(original, flags=(original.flags & ~changed_flags) | (current.flags & changed_flags),
                               bypass=original.bypass if current.bypass == applied.bypass else current.bypass,
                               pac=original.pac if current.pac == applied.pac else current.pac)
            restored = _without_legacy_test_settings(restored)
            if restored != current:
                self._write(restored)
            return restored
        return None

    def _guard(self, token):
        ready = self.directory / (token + ".ready")
        args = [sys.executable]
        if not getattr(sys, "frozen", False):
            args.append(str(Path(__file__).resolve().parents[1] / "main.py"))
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
        child = subprocess.Popen([*args, "--watch-system-proxy", token], env=env,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            until = time.monotonic() + 6
            while child.poll() is None and time.monotonic() < until:
                if ready.exists():
                    return
                time.sleep(.04)
            raise ProxyError("代理恢复进程未就绪，请重试。")
        finally:
            ready.unlink(missing_ok=True)

    def status(self, *, check_legacy=False):
        """Return whether this session owns the setting, recovering stale leases."""
        if not check_legacy and not self.path.exists() and self.listener is None:
            return False
        with self._lock():
            record = self._record()
            if not record:
                if check_legacy:
                    current = self.windows.read()
                    repaired = _without_legacy_test_settings(current)
                    if repaired != current and self.windows.read() == current:
                        self._write(repaired)
                self._close_listener()
                return False
            target = _matching_target(record, self.windows.read())
            if not _alive(record["owner"]) or target and target["core"] and not _alive(target["core"]):
                self._restore(record)
                self.path.unlink()
                self._close_listener()
                return False
            if not target:
                self.path.unlink()
                self._close_listener()
                return False
            if record["owner"] != self.owner:
                raise ProxyError("另一会话正在管理系统代理。")
            return True

    def disable(self, *, exiting=False):
        with self._lock():
            record = self._record()
            if not record:
                self._close_listener()
                return "已关闭"
            if record["owner"] != self.owner and _alive(record["owner"]):
                if exiting:
                    return "由另一会话管理"
                raise ProxyError("另一会话正在管理系统代理。")
            restored = self._restore(record)
            self.path.unlink()
            self._close_listener()
            if not restored:
                return "已由系统或其他软件更改"
            return "已恢复原系统代理" if restored.configured else "已关闭"

    def apply(self, engine, proxy, *, confirmed=None, commit=None):
        """Validate the route, then update Windows and optional config as one operation."""
        if not engine.allow_process_control:
            raise ProxyError("当前会话未开放系统代理控制。")
        if proxy["mode"] == "builtin":
            server, core = engine.embedded.system_endpoint()
            host, port = server.rsplit(":", 1)
            upstream = (host, int(port))
        else:
            host = proxy["host"].strip().removeprefix("[").removesuffix("]")
            if not host or any(c.isspace() or c in "/@=;\\?#" for c in host):
                raise ProxyError("请填写有效的外部代理主机名或 IP 地址。")
            try:
                with socket.create_connection((host, proxy["port"]), proxy["timeout_ms"] / 1000) as sock:
                    upstream = sock.getpeername()[:2]
                    if self.listener and upstream == ("127.0.0.1", self.listener.port):
                        raise ProxyError("外部代理不能指向 Harness 自己的系统入口。")
            except (OSError, UnicodeError):
                raise ProxyError("外部代理端口不可达，请检查地址和端口。") from None
            core = None
        with self._lock():
            current = self.windows.read()
            old = self._record()
            if old and old["owner"] != self.owner:
                raise ProxyError("请先刷新系统代理状态。")
            if old:
                target = _matching_target(old, current)
                if target is None:
                    self.path.unlink()
                    self._close_listener()
                    old = None
                else:
                    # Carry third-party edits across a later preset/mode switch.
                    previous = ProxySettings(**target["settings"])
                    base = dict(old["original"])
                    for field in ("bypass", "pac"):
                        if getattr(previous, field) != getattr(current, field):
                            base[field] = getattr(current, field)
                    old = {**old, "original": base}
            if commit and not old:
                raise ProxyError("系统代理已被更改，请重新保存配置。")
            if not old and current.configured and confirmed != current:
                raise ConfirmTakeover(current)
            if not self.listener:
                self.listener = MeteredListener(upstream)
            previous_upstream = self.listener.target
            desired = ProxySettings(3, f"127.0.0.1:{self.listener.port}", ConfigManager.windows_bypass(proxy), "")
            route = {"settings": asdict(desired), "core": core}
            record = dict(old or {"token": uuid.uuid4().hex, "owner": self.owner,
                                  "original": asdict(_without_legacy_test_settings(current)), "targets": []})
            record["targets"] = [*record["targets"], route]
            record["before"] = asdict(current)
            attempted_write = False
            try:
                atomic_json(self.path, record)
                if not old:
                    self._guard(record["token"])
                if self.windows.read() != current:
                    raise ProxyError("系统代理刚刚发生变化，请重新操作。")
                if desired != current:
                    attempted_write = True
                    self._write(desired)
                committed = {**record, "targets": [route]}
                del committed["before"]
                atomic_json(self.path, committed)
                if commit:
                    commit()
                self.listener.target = upstream
            except Exception:
                self.listener.target = previous_upstream
                if attempted_write:
                    self._restore(record, asdict(current))
                if old:
                    atomic_json(self.path, old)
                else:
                    self.path.unlink(missing_ok=True)
                    self._close_listener()
                raise

    def watch(self, token):
        # Handshake before taking the lock: the enabling process holds it.
        if not self.path.exists() or (self._record() or {}).get("token") != token:
            return
        ready = self.directory / (token + ".ready")
        ready.touch()
        try:
            while True:
                time.sleep(.6)
                try:
                    with self._lock():
                        record = self._record()
                        if not record or record["token"] != token:
                            return
                        core = record["targets"][-1]["core"]
                        if _alive(record["owner"]) and (not core or _alive(core)):
                            continue
                        self._restore(record)
                        self.path.unlink()
                        return
                except (OSError, ProxyError):
                    time.sleep(2)
        finally:
            ready.unlink(missing_ok=True)

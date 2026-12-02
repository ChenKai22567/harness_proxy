import ctypes
from contextlib import ExitStack
from ctypes import wintypes
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import uuid

from core.proxy_profiles import ProxyError
from core.system_proxy import ConfirmTakeover, SystemProxy
from core.windows_proxy import ProxySettings, WindowsProxy
from core.embedded_proxy import atomic_json


class MemorySettings:
    def __init__(self):
        self.current = ProxySettings(13, "", "intranet", "https://example.invalid/proxy.pac")

    def read(self):
        return self.current

    def write(self, current):
        self.current = current


class SystemProxyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(WindowsProxy, "write", side_effect=AssertionError(
            "System proxy tests must never change the signed-in user's Internet Options")))
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.windows = MemorySettings()
        self.service = SystemProxy(directory.name, self.windows)
        self.guard = self.enterContext(patch.object(self.service, "_guard"))
        self.engine = Mock(allow_process_control=True)
        self.engine.embedded.system_endpoint.return_value = ("127.0.0.1:44101", self.service.owner)
        self.proxy = dict(mode="builtin", bypass="intranet", timeout_ms=200)

    def enable(self):
        self.service.apply(self.engine, self.proxy, confirmed=self.windows.read())

    def test_confirmation_is_bound_to_exact_snapshot(self):
        with self.assertRaises(ConfirmTakeover) as first:
            self.service.apply(self.engine, self.proxy)
        self.windows.current = replace(self.windows.current, bypass="changed")
        with self.assertRaises(ConfirmTakeover):
            self.service.apply(self.engine, self.proxy, confirmed=first.exception.current)
        self.assertFalse(self.service.path.exists())
        self.guard.assert_not_called()

    def test_mode_switch_and_failed_disk_commit_restore(self):
        original = self.windows.current
        self.enable()
        previous = self.windows.current
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            candidate = dict(self.proxy, mode="external", host="127.0.0.1", port=sock.getsockname()[1])
            with self.assertRaises(OSError):
                self.service.apply(self.engine, candidate, commit=Mock(side_effect=OSError))
            self.assertEqual(previous, self.windows.current)
            self.service.apply(self.engine, candidate, commit=Mock())
        with self.assertRaises(ProxyError):
            self.service.apply(self.engine, candidate, commit=Mock())
        self.assertEqual(self.windows.current.server, previous.server)
        self.assertEqual(self.service.listener.target, ("127.0.0.1", candidate["port"]))
        self.assertTrue(self.service.status())
        self.assertEqual(self.service.disable(), "已恢复原系统代理")
        self.assertEqual(original, self.windows.current)
        self.guard.assert_called_once()

    def test_third_party_edits_and_crash_recovery(self):
        original = self.windows.current
        self.enable()
        self.windows.current = replace(self.windows.current, bypass="edited")
        with patch("core.system_proxy._alive", return_value=False):
            self.assertFalse(self.service.status())
        self.assertEqual(self.windows.current, replace(original, bypass="edited"))
        self.enable()
        self.windows.current = original
        self.service.disable()
        self.assertEqual(original, self.windows.current)
        self.assertFalse(self.service.path.exists())

    def test_restore_failure_keeps_journal_until_retry(self):
        original = self.windows.current
        self.enable()
        with patch.object(self.windows, "write", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.service.disable()
        self.assertTrue(self.service.path.is_file())
        self.service.disable()
        self.assertEqual(self.windows.current, original)

    def test_meter_counts_both_directions_and_closes_idle_tunnel(self):
        from core.traffic_meter import MeteredListener
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            server.settimeout(3)
            meter = MeteredListener(server.getsockname())
            try:
                with socket.create_connection(("127.0.0.1", meter.port), 3) as client:
                    peer, _ = server.accept()
                    with peer:
                        peer.settimeout(3)
                        client.sendall(b"up")
                        self.assertEqual(peer.recv(2), b"up")
                        peer.sendall(b"down")
                        self.assertEqual(client.recv(4), b"down")
                        end = time.monotonic() + 2
                        while (meter.uploaded, meter.downloaded) != (2, 4) and time.monotonic() < end:
                            time.sleep(.01)
                        self.assertEqual((meter.uploaded, meter.downloaded), (2, 4))
                        meter.close()
                        self.assertFalse(meter._thread.is_alive())
                        self.assertEqual(client.recv(1), b"")
            finally:
                meter.close()

    def test_wininet_session_routes_and_crash_recovery(self):
        from test_embedded_proxy import EXE
        if not EXE.exists():
            self.skipTest("Requires the bundled Mihomo core")
        native_routes(self.service.directory)

    def test_restore_legacy_manual_proxy_preserves_unrelated_settings(self):
        original = ProxySettings(11, "a" * 32 + ".invalid:32497", "intranet", "")
        self.windows.current = original
        self.enable()
        # Simulate a journal saved by the previous release.
        record = self.service._record()
        record["original"] = asdict(original)
        atomic_json(self.service.path, record)
        self.assertEqual(self.service.disable(), "已关闭")
        self.assertEqual(self.windows.current, replace(original, flags=9, server=""))

    def test_restore_real_manual_proxy_even_if_currently_offline(self):
        for address in ("proxy.corp:32497", "127.0.0.1:32498", "other.invalid:32497"):
            with self.subTest(address=address):
                original = ProxySettings(3, address, "<local>", "")
                self.windows.current = original
                self.enable()
                self.assertEqual(self.service.disable(), "已恢复原系统代理")
                self.assertEqual(self.windows.current, original)

    def test_startup_repairs_only_legacy_fields_when_already_off(self):
        cases = (
            (ProxySettings(11, "f" * 32 + ".invalid:32497", "corp", ""), ProxySettings(9, "", "corp", "")),
            (ProxySettings(7, "proxy.corp:8080", "", "https://example.invalid/test.pac"),
             ProxySettings(3, "proxy.corp:8080", "", "")),
            (ProxySettings(7, "a" * 32 + ".invalid:32497", "", "https://intranet/p.pac"),
             ProxySettings(5, "", "", "https://intranet/p.pac")),
        )
        for original, expected in cases:
            with self.subTest(original=original):
                self.windows.current = original
                self.assertFalse(self.service.status(check_legacy=True))
                self.assertEqual(self.windows.read(), expected)
                with patch.object(self.windows, "write", side_effect=AssertionError):
                    self.assertFalse(self.service.status(check_legacy=True))

    def test_startup_preserves_a_concurrent_edit(self):
        marker = ProxySettings(3, "a" * 32 + ".invalid:32497", "", "")
        with patch.object(self.windows, "read", side_effect=[marker, self.windows.current]), \
             patch.object(self.windows, "write", side_effect=AssertionError):
            self.assertFalse(self.service.status(check_legacy=True))

    def test_card_import_confirmation_and_tray_toggle(self):
        from core.config_manager import ConfigManager
        from core.embedded_proxy import EmbeddedProxy, temporary_ports
        from gui.main_window import MainWindow
        from gui.tray_manager import TrayManager
        from test_embedded_proxy import EXE, server
        if not EXE.exists():
            self.skipTest("Requires the bundled Mihomo core")
        stack = self.enterContext(ExitStack())
        directory = self.service.directory
        upstream = server(stack, b"test")
        source = directory / "nodes.yml"
        source.write_text(json.dumps({"proxies": [dict(name="test", type="http", server="127.0.0.1",
                                                      port=upstream.server_port)]}))
        cfg = ConfigManager(directory / "config.json")
        core = EmbeddedProxy(directory / "core", EXE, temporary_ports())
        stack.callback(core.stop)
        for name, instance in [("gui.system_proxy_row.SystemProxy", self.service),
                               ("gui.main_window.ConfigManager", cfg),
                               ("core.launcher_engine.EmbeddedProxy", core)]:
            stack.enter_context(patch(name, return_value=instance))
        stack.enter_context(patch.object(TrayManager, "start"))
        stack.enter_context(patch.object(MainWindow, "_start_single_instance_server"))
        stack.enter_context(patch.object(MainWindow, "_start_background_monitor"))
        app = MainWindow()
        def until(ready):
            deadline = time.monotonic() + 6
            while not ready() and time.monotonic() < deadline:
                app.update()
                time.sleep(.01)
            self.assertTrue(ready())
        try:
            app.update()
            row = app.global_proxy
            self.assertFalse(app.proxy_addr_badge.winfo_ismapped())
            row.switch.canvas.event_generate("<ButtonRelease-1>")
            until(lambda: app._profile_dialog is not None)
            with patch("gui.proxy_dialog.filedialog.askopenfilename", return_value=str(source)):
                app._profile_dialog.import_file()
            # Schedule dialog replies on Tk's queue because wait_window is modal.
            def answer(accept):
                if row.prompt:
                    if accept:
                        row.prompt._accept()
                    else:
                        row.prompt.destroy()
                else:
                    app.after(20, lambda: answer(accept))
            answer(False)
            until(lambda: row.note == "已取消接管")
            self.assertFalse(row.active)
            original = self.windows.read()
            menu = app.tray._build_menu()
            item = next(i for i in menu.items if str(i.text) == "全局代理")
            answer(True)
            item(None)
            until(lambda: row.active)
            self.assertTrue(item.checked)
            self.assertEqual(self.windows.read().server, f"127.0.0.1:{row.backend.listener.port}")
            self.assertEqual(row.backend.listener.target, ("127.0.0.1", core.ports["system"]))
            with patch.object(core, "_delay_probe", return_value=lambda _: 48):
                app.delay_btn.invoke()
                until(lambda: app.delay_btn.cget("text") == "延迟 48 ms")
            self.assertEqual(core.delays.snapshot()["records"]["test"][0], 48)
            candidate = cfg.snapshot()
            candidate["proxy"].update(mode="external", port=upstream.server_port)
            row.save_config(candidate, app._update_preset_display, self.fail)
            until(lambda: not row.busy)
            self.assertTrue(row.active)
            self.assertEqual(row.backend.listener.target, ("127.0.0.1", upstream.server_port))
            item(None)
            until(lambda: not row.active)
            self.assertEqual(self.windows.read(), original)
            self.assertFalse(item.checked)
            answer(True)
            row.switch.canvas.focus_force()
            row.switch.canvas.event_generate("<space>")
            until(lambda: row.active)
            app._force_exit_app()
            until(lambda: not app.is_running)
            self.assertEqual(self.windows.read(), original)
        finally:
            if app.is_running:
                app._force_exit_app()


def session_request(settings, url):
    """Exercise real WinINet HTTP using only options scoped to this session."""
    dll = ctypes.WinDLL("wininet", use_last_error=True)
    handle = wintypes.HANDLE
    string = wintypes.LPCWSTR
    dword = wintypes.DWORD
    dll.InternetOpenW.argtypes = [string, dword, string, string, dword]
    dll.InternetOpenW.restype = handle
    dll.InternetOpenUrlW.argtypes = [handle, string, string, dword, dword, ctypes.c_size_t]
    dll.InternetOpenUrlW.restype = handle
    dll.InternetReadFile.argtypes = [handle, ctypes.c_void_p, dword, ctypes.POINTER(dword)]
    dll.InternetCloseHandle.argtypes = [handle]
    with ExitStack() as stack:
        access = 3 if settings.flags & 2 else 1  # PROXY / DIRECT; never PRECONFIG.
        session = dll.InternetOpenW("Harness route test", access, settings.server or None,
                                    settings.bypass or None, 0)
        if not session:
            raise ctypes.WinError(ctypes.get_last_error())
        stack.callback(dll.InternetCloseHandle, session)
        request = dll.InternetOpenUrlW(session, url, None, 0, 0x84000000, 0)
        if not request:
            raise ctypes.WinError(ctypes.get_last_error())
        stack.callback(dll.InternetCloseHandle, request)
        buffer = ctypes.create_string_buffer(64)
        count = dword()
        if not dll.InternetReadFile(request, buffer, len(buffer), ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.raw[:count.value]


class FixtureSettings:
    """Share simulated OS settings with the recovery subprocess via a test file."""
    def __init__(self, directory):
        self.path = Path(directory) / "fixture-settings.json"

    def read(self):
        return ProxySettings(**json.loads(self.path.read_text(encoding="utf8")))

    def write(self, settings):
        atomic_json(self.path, asdict(settings))


def native_routes(directory):
    from test_embedded_proxy import EXE, server
    from core.embedded_proxy import EmbeddedProxy, temporary_ports
    with ExitStack() as stack:
        windows = FixtureSettings(directory)
        windows.write(ProxySettings(11, uuid.uuid4().hex + ".invalid:32497", "", ""))
        upstreams = [server(stack, n.encode()) for n in ("A", "B")]
        local = server(stack, b"LOCAL")
        cfg = directory / "nodes.yaml"
        cfg.write_text(json.dumps({"proxies": [
            dict(name=s.body.decode(), type="http", server="127.0.0.1", port=s.server_port)
            for s in upstreams]}))
        core = EmbeddedProxy(directory / "core", EXE, temporary_ports())
        stack.callback(core.stop)
        core.install(file=cfg)
        svc = SystemProxy(directory, windows)
        original = windows.read()
        engine = Mock(allow_process_control=True, embedded=core)
        proxy = dict(mode="builtin", bypass="localhost")
        children = []
        def guard(token):
            child = subprocess.Popen([sys.executable, __file__, "--watch-fixture", str(directory), token],
                                     env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])))
            children.append(child)
            until = time.monotonic() + 5
            while not (directory / (token + ".ready")).exists():
                if child.poll() is not None or time.monotonic() > until:
                    raise RuntimeError("Watch process failed to start")
                time.sleep(.03)
        with patch.object(svc, "_guard", side_effect=guard):
            try:
                svc.apply(engine, proxy, confirmed=original)
                assert session_request(windows.read(), "http://harness-test.invalid/first") == b"A"
                core.select("codex", "B")
                assert session_request(windows.read(), "http://harness-test.invalid/second") == b"A"
                core.select("shared", "B")
                assert session_request(windows.read(), "http://harness-test.invalid/third") == b"B"
                totals = svc.listener.uploaded, svc.listener.downloaded
                assert min(totals) > 0
                assert session_request(windows.read(), f"http://127.0.0.1:{local.server_port}/callback") == b"LOCAL"
                assert totals == (svc.listener.uploaded, svc.listener.downloaded)
                assert svc.disable() == "已关闭"
                children[0].wait(timeout=8)
                direct = replace(original, flags=9, server="")
                assert windows.read() == direct
                assert session_request(direct, f"http://127.0.0.1:{local.server_port}/off") == b"LOCAL"
                svc.apply(engine, proxy)
                core.stop()
                children[1].wait(timeout=8)
                assert windows.read() == direct and not svc.path.exists()
                assert session_request(direct, f"http://127.0.0.1:{local.server_port}/recovered") == b"LOCAL"
            finally:
                svc.disable()
                for child in children:
                    child.wait(timeout=8)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--watch-fixture":
        _, _, directory, token = sys.argv
        SystemProxy(directory, FixtureSettings(directory)).watch(token)
    else:
        unittest.main()
